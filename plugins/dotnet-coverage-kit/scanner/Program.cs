using System.Text.Json;
using System.Text.Json.Serialization;
using System.Text.RegularExpressions;
using Microsoft.CodeAnalysis;
using Microsoft.CodeAnalysis.CSharp;
using Microsoft.CodeAnalysis.CSharp.Syntax;

// unit-scope --root <repo> --out <json> [--skip <path>]... [--define SYMBOL]...
//
// Decides, for every line of C#, whether a unit test can reach it. The default answer is YES.
// A line is only "blocked" when every route to it runs through a catalogued blocker (blockers.json).
// The scanner reads syntax only, so it needs no build. The report step corrects it with evidence:
// a line that a test has executed is testable, whatever this tool says.

var root = "."; var output = "unit-scope.json";
var skip = new List<string>(); var defines = new List<string> { "DEBUG", "TRACE" };
for (var i = 0; i + 1 < args.Length; i += 2)
{
    switch (args[i])
    {
        case "--root": root = args[i + 1]; break;
        case "--out": output = args[i + 1]; break;
        case "--skip": skip.Add(args[i + 1].Replace('\\', '/').Trim('/')); break;
        case "--define": defines.Add(args[i + 1]); break;
        default: Console.Error.WriteLine($"Unknown argument {args[i]}"); return 2;
    }
}
root = Path.GetFullPath(root);

var json = new JsonSerializerOptions { PropertyNamingPolicy = JsonNamingPolicy.CamelCase, DefaultIgnoreCondition = JsonIgnoreCondition.WhenWritingNull };
using var stream = typeof(Blocker).Assembly.GetManifestResourceStream("blockers.json");
var catalogue = JsonSerializer.Deserialize<Catalogue>(stream, json);

var files = new List<SourceFile>();
var options = CSharpParseOptions.Default.WithLanguageVersion(LanguageVersion.Preview).WithPreprocessorSymbols(defines);
foreach (var path in Directory.EnumerateFiles(root, "*.cs", new EnumerationOptions { RecurseSubdirectories = true, AttributesToSkip = FileAttributes.ReparsePoint }))
{
    var rel = Path.GetRelativePath(root, path).Replace('\\', '/');
    if (Regex.IsMatch(rel, @"(^|/)(bin|obj|\.git|node_modules|coverage|\.claude)/")) continue;
    if (skip.Any(s => rel.StartsWith(s + "/", StringComparison.OrdinalIgnoreCase))) continue;
    files.Add(new SourceFile(rel, CSharpSyntaxTree.ParseText(File.ReadAllText(path), options, path).GetRoot()));
}

var analyzer = new Analyzer(catalogue, files);
analyzer.Run();
var result = new ScanResult(1, catalogue.Blockers.ToDictionary(b => b.Id, b => new BlockerText(b.TestType, b.Needs, b.Why, b.Unlock)), analyzer.Results);
Directory.CreateDirectory(Path.GetDirectoryName(Path.GetFullPath(output)));
File.WriteAllText(output, JsonSerializer.Serialize(result, json));
Console.WriteLine($"unit-scope: {files.Count} files, {analyzer.Results.Sum(f => f.Blocked.Count)} blocked range(s) in {analyzer.Results.Count(f => f.Blocked.Count > 0)} file(s)");
return 0;

record Catalogue(List<Blocker> Blockers);
record Blocker(string Id, string Call, bool OnJoinedQuery, string New, bool NoArgsOnly, bool NewDbContextWithConnection, bool Startup, bool Razor,
    string BaseType, string TestType, string Needs, string Why, string Unlock);
record BlockerText(string TestType, string Needs, string Why, string Unlock);
record ScanResult(int Version, Dictionary<string, BlockerText> Blockers, List<FileResult> Files);
record FileResult(string Path, bool Generated, List<int> NoLogic, List<BlockedRange> Blocked, List<MethodSpan> Methods, List<MethodSpan> Unused);
record BlockedRange(string Type, string Method, int From, int To, string Blocker, int EvidenceLine, string Evidence, string Via, string Summary, bool WholeMethod, int? PastLine);
record MethodSpan(string Type, string Method, int From, int To);
record SourceFile(string Path, SyntaxNode Root);
record Hit(string Blocker, int Line, string Text, string Via);

class Analyzer(Catalogue catalogue, List<SourceFile> files)
{
    public List<FileResult> Results { get; } = [];

    // Members that cannot be entered without hitting a blocker. Grown to a fixed point so a thin
    // wrapper around a blocked helper is blocked too.
    readonly Dictionary<string, Hit> _blockedMembers = [];
    readonly Dictionary<string, Hit> _blockedTypes = [];
    readonly HashSet<string> _dbContexts = new(StringComparer.Ordinal);
    string _type;
    HashSet<string> _typeMembers = [];
    readonly Dictionary<string, HashSet<string>> _usedNames = [];

    // A private method whose name nothing in its class mentions can never run. Attributes, overrides,
    // partial and extern methods are left alone: something outside the class may call them.
    bool IsUnused(TypeDeclarationSyntax type, MethodDeclarationSyntax m) =>
        type is not InterfaceDeclarationSyntax
        && m.AttributeLists.Count == 0 && m.ExplicitInterfaceSpecifier == null
        && !m.Modifiers.Any(k => k.Kind() is SyntaxKind.PublicKeyword or SyntaxKind.InternalKeyword or SyntaxKind.ProtectedKeyword
            or SyntaxKind.OverrideKeyword or SyntaxKind.PartialKeyword or SyntaxKind.ExternKeyword or SyntaxKind.VirtualKeyword or SyntaxKind.AbstractKeyword)
        && !(m.ParameterList.Parameters.FirstOrDefault()?.Modifiers.Any(SyntaxKind.ThisKeyword) ?? false)
        && !(_usedNames.TryGetValue(FullName(type), out var used) && used.Contains(m.Identifier.ValueText));
    
    static bool OnOtherObject(SimpleNameSyntax name, string ownType) => name.Parent switch
    {
        MemberAccessExpressionSyntax ma when ma.Name == name => ma.Expression switch
        {
            ThisExpressionSyntax or BaseExpressionSyntax => false,
            SimpleNameSyntax t => t.Identifier.Text != ownType,
            QualifiedNameSyntax q => q.Right.Identifier.Text != ownType,
            _ => true,
        },
        MemberBindingExpressionSyntax => true,
        _ => false,
    };

    // Past: the last line of the blocker itself. Coverage beyond it proves a test got through.
    // Zero means any executed line proves it; null means the range only follows a blocker.
    List<(SyntaxNode Node, Hit Hit, int? Past)> _ranges = [];

    public void Run()
    {
        foreach (var type in files.SelectMany(f => f.Root.DescendantNodes().OfType<TypeDeclarationSyntax>()))
            if (type.BaseList?.Types.Any(t => Regex.IsMatch(SimpleName(t.Type), "(DbContext|DBContext|ContextBase)$")) == true)
                _dbContexts.Add(type.Identifier.Text);

        // Every name used inside each type, across partial files and nested types, plus words in its strings.
        // `other.Name(...)` and `other?.Name(...)` call a member of another object, so they do not keep
        // this type's private method of the same name alive; `this.Name` and `base.Name` do.
        foreach (var type in files.SelectMany(f => f.Root.DescendantNodes().OfType<TypeDeclarationSyntax>()))
        {
            var words = _usedNames.TryGetValue(FullName(type), out var w) ? w : _usedNames[FullName(type)] = new HashSet<string>(StringComparer.Ordinal);
            foreach (var token in type.DescendantTokens())
                if (token.IsKind(SyntaxKind.IdentifierToken) && token.Parent is SimpleNameSyntax name)
                {
                    if (!OnOtherObject(name, type.Identifier.Text)) words.Add(token.ValueText);
                }
                else if (token.IsKind(SyntaxKind.StringLiteralToken) || token.IsKind(SyntaxKind.InterpolatedStringTextToken))
                    foreach (Match m in Regex.Matches(token.ValueText, @"\w+")) words.Add(m.Value);
        }

        int before;
        do
        {
            before = _blockedMembers.Count + _blockedTypes.Count;
            foreach (var file in files) Scan(file, null);
        } while (_blockedMembers.Count + _blockedTypes.Count != before);

        foreach (var file in files)
        {
            var result = new FileResult(file.Path, IsGenerated(file), [], [], [], []);
            if (!result.Generated) Scan(file, result);
            Results.Add(result);
        }
    }

    static bool IsGenerated(SourceFile file)
    {
        if (Regex.IsMatch(file.Path, @"(\.g\.cs|\.g\.i\.cs|\.Designer\.cs|ModelSnapshot\.cs|AssemblyInfo\.cs)$|(^|/)Migrations/", RegexOptions.IgnoreCase)) return true;
        var header = string.Concat(file.Root.GetLeadingTrivia().Take(20).Select(t => t.ToString()));
        return Regex.IsMatch(header, @"<auto-generated|Generated by the protocol buffer compiler", RegexOptions.IgnoreCase);
    }

    void Scan(SourceFile file, FileResult result)
    {
        foreach (var type in file.Root.DescendantNodes().OfType<TypeDeclarationSyntax>()) ScanType(type, result);
        var global = file.Root.ChildNodes().OfType<GlobalStatementSyntax>().ToList();
        if (global.Count == 0 || result == null) return;
        result.Blocked.Add(new BlockedRange("Program", "Main", Line(global[0]), EndLine(global[^1]), "app-startup", Line(global[0]), Snippet(global[0]), null, null, true, 0));
        result.Methods.Add(new MethodSpan("Program", "Main", Line(global[0]), EndLine(global[^1])));
    }

    void ScanType(TypeDeclarationSyntax type, FileResult result)
    {
        _type = FullName(type);
        _typeMembers = type.Members.SelectMany(MemberNames).ToHashSet();

        var typeHit = TypeHit(type);
        if (typeHit != null) _blockedTypes.TryAdd(_type, typeHit);
        _blockedTypes.TryGetValue(_type, out typeHit);

        // A class whose fields connect on creation cannot be loaded in a test, so its field lines go too.
        if (result != null && typeHit?.Via is "static field" or "field")
            foreach (var field in type.Members.OfType<FieldDeclarationSyntax>()
                .Where(f => f.Declaration.Variables.Any(v => v.Initializer != null) && (typeHit.Via == "static field" || !f.Modifiers.Any(SyntaxKind.StaticKeyword))))
                result.Blocked.Add(new BlockedRange(_type, "(fields)", Line(field), EndLine(field), typeHit.Blocker, typeHit.Line, typeHit.Text, typeHit.Via, Summary(field), true, 0));

        foreach (var member in type.Members)
        {
            if (member is TypeDeclarationSyntax or DelegateDeclarationSyntax or EnumDeclarationSyntax or BaseFieldDeclarationSyntax) continue;

            if (member is PropertyDeclarationSyntax { ExpressionBody: null } auto && auto.AccessorList?.Accessors.All(a => a.Body == null && a.ExpressionBody == null) == true)
            {
                result?.NoLogic.AddRange(Enumerable.Range(Line(auto), EndLine(auto) - Line(auto) + 1));
                continue;
            }

            foreach (var (name, body, isStatic) in Bodies(member))
            {
                _ranges = [];
                // A static method of a blocked type can still be called on its own, unless the block
                // comes from the type's static initialiser.
                var entry = typeHit != null && (!isStatic || typeHit.Via == "static field") ? typeHit : StartupHit(type, member, name);
                var key = _type + "." + name;
                if (entry != null)
                {
                    if (member is not ConstructorDeclarationSyntax) _blockedMembers.TryAdd(key, entry);
                    _ranges.Add((member is BasePropertyDeclarationSyntax ? body : member, entry, 0));
                }
                else if (body != null)
                {
                    Walk(body, out var blockedBy);
                    if (blockedBy != null && MustHit(body))
                    {
                        if (member is ConstructorDeclarationSyntax && !isStatic) _blockedTypes.TryAdd(_type, blockedBy with { Via = "constructor" });
                        else if (type.Members.SelectMany(MemberNames).Count(n => n == name) == 1) _blockedMembers.TryAdd(key, blockedBy);
                    }
                }

                if (result == null) continue;
                result.Methods.Add(new MethodSpan(_type, name, Line(member), EndLine(member)));
                if (member is MethodDeclarationSyntax method && IsUnused(type, method)) result.Unused.Add(new MethodSpan(_type, name, Line(member), EndLine(member)));
                foreach (var (node, hit, past) in _ranges)
                    result.Blocked.Add(new BlockedRange(_type, name, Line(node), EndLine(node), hit.Blocker, hit.Line, hit.Text, hit.Via, Summary(member), entry != null || node == body, past));
            }
        }
    }

    Hit TypeHit(TypeDeclarationSyntax type)
    {
        foreach (var b in catalogue.Blockers.Where(b => b.BaseType != null))
        {
            var match = type.BaseList?.Types.FirstOrDefault(t => Regex.IsMatch(SimpleName(t.Type), b.BaseType));
            if (match != null) return new Hit(b.Id, Line(match), $"class {type.Identifier.Text} : {match}", "base class");
        }
        foreach (var field in type.Members.OfType<FieldDeclarationSyntax>())
            foreach (var v in field.Declaration.Variables.Where(v => v.Initializer != null))
            {
                // Lambdas in an initialiser (Lazy<T>, factories) do not run when the field is created.
                var hit = Find(v.Initializer.Value, intoLambdas: false);
                if (hit != null) return hit with { Via = field.Modifiers.Any(SyntaxKind.StaticKeyword) ? "static field" : "field" };
            }
        return null;
    }

    Hit StartupHit(TypeDeclarationSyntax type, MemberDeclarationSyntax member, string name)
    {
        var startup = catalogue.Blockers.FirstOrDefault(b => b.Startup);
        if (startup == null || member is not MethodDeclarationSyntax m) return null;
        var typeName = type.Identifier.Text;
        var parameters = m.ParameterList.Parameters;
        var isStartup =
            (name == "Main" && m.Modifiers.Any(SyntaxKind.StaticKeyword))
            || (typeName == "Program" && Regex.IsMatch(name, "^(CreateHostBuilder|CreateWebHostBuilder|BuildWebHost)$"))
            || (typeName.EndsWith("Startup") && parameters.Any(p => Regex.IsMatch(SimpleName(p.Type), "^(IServiceCollection|IApplicationBuilder|ContainerBuilder|IWebHostEnvironment|IHostEnvironment)$")))
            || (name == "Load" && parameters.Any(p => SimpleName(p.Type) == "ContainerBuilder"))
            || (parameters.FirstOrDefault() is { } first && first.Modifiers.Any(SyntaxKind.ThisKeyword)
                && Regex.IsMatch(SimpleName(first.Type), "^(IServiceCollection|IApplicationBuilder|ContainerBuilder|IHostBuilder|IWebHostBuilder|WebApplicationBuilder)$"));
        return isStartup ? new Hit(startup.Id, Line(m), $"{typeName}.{name}", null) : null;
    }

    // Returns true when execution can carry on past the node WITHOUT having met a blocker.
    // `blockedBy` is the first blocker met inside it. Everything unreachable without a blocker is
    // recorded in _ranges.
    bool Walk(SyntaxNode node, out Hit blockedBy)
    {
        blockedBy = null;
        switch (node)
        {
            case null: return true;
            case BlockSyntax block:
            {
                var open = Sequence(block.Statements, out blockedBy);
                // Locals that only feed the blocker leave nothing to check, so they go with it.
                var first = block.Statements.FirstOrDefault(s => !IsPreparation(s));
                if (first != null && blockedBy != null && AlwaysBlocked(first))
                    _ranges.Add((block, blockedBy, _ranges.FirstOrDefault(r => r.Node == first).Past ?? EndLine(first)));
                return open;
            }

            case IfStatementSyntax s:
            {
                if (Guard(s, s.Condition, out blockedBy)) return false;
                var then = Walk(s.Statement, out var h1);
                var other = Walk(s.Else?.Statement, out var h2);
                blockedBy = h1 ?? h2;
                return then || other;
            }
            case SwitchStatementSyntax s:
            {
                if (Guard(s, s.Expression, out blockedBy)) return false;
                var through = !s.Sections.Any(x => x.Labels.OfType<DefaultSwitchLabelSyntax>().Any());
                foreach (var section in s.Sections)
                {
                    through |= Sequence(section.Statements, out var h);
                    blockedBy ??= h;
                }
                return through;
            }

            // A loop can run zero times, so the code after it stays reachable.
            case ForEachStatementSyntax s:
                if (Guard(s, s.Expression, out blockedBy)) return false;
                Walk(s.Statement, out blockedBy);
                return true;
            case WhileStatementSyntax s:
                if (Guard(s, s.Condition, out blockedBy)) return false;
                Walk(s.Statement, out blockedBy);
                return true;
            case ForStatementSyntax s:
                Walk(s.Statement, out blockedBy);
                return true;

            case UsingStatementSyntax s:
                if (Guard(s, (SyntaxNode)s.Declaration ?? s.Expression, out blockedBy)) return false;
                return Walk(s.Statement, out blockedBy);
            case DoStatementSyntax s: return Walk(s.Statement, out blockedBy);
            case LockStatementSyntax s: return Walk(s.Statement, out blockedBy);
            case CheckedStatementSyntax s: return Walk(s.Block, out blockedBy);
            case LabeledStatementSyntax s: return Walk(s.Statement, out blockedBy);

            case TryStatementSyntax s:
            {
                var through = Walk(s.Block, out blockedBy);
                // A catch is reachable by making an earlier, fakeable statement throw. When the very
                // first statement is the blocker there is nothing earlier to throw.
                var nothingEarlier = blockedBy != null && s.Block.Statements.FirstOrDefault() is { } first && _ranges.Any(r => r.Node == first);
                foreach (var c in s.Catches)
                {
                    if (nothingEarlier) _ranges.Add((c, blockedBy, null));
                    else through |= Walk(c.Block, out _);
                }
                if (s.Finally != null)
                {
                    if (nothingEarlier) _ranges.Add((s.Finally, blockedBy, null));
                    else Walk(s.Finally.Block, out _);
                }
                return through;
            }

            case LocalFunctionStatementSyntax: return true;
            case ReturnStatementSyntax or ThrowStatementSyntax:
                Guard(node, node, out blockedBy);
                return false;
            default:
                return !Guard(node, node, out blockedBy);
        }
    }

    bool Sequence(SyntaxList<StatementSyntax> statements, out Hit blockedBy)
    {
        blockedBy = null;
        var open = true; Hit last = null;
        foreach (var statement in statements)
        {
            if (open)
            {
                open = Walk(statement, out var hit);
                blockedBy ??= hit;
                if (!open) last = hit;
            }
            else if (last != null && statement is not LocalFunctionStatementSyntax) _ranges.Add((statement, last, null));
        }
        return open;
    }

    // Blocks `whole` when `part`, which always runs first, contains a blocker.
    bool Guard(SyntaxNode whole, SyntaxNode part, out Hit hit)
    {
        hit = part == null ? null : Find(part, intoLambdas: true);
        if (hit == null) return false;
        _ranges.Add((whole, hit, EndLine(part)));
        return true;
    }

    static bool IsPreparation(StatementSyntax statement) =>
        statement is LocalDeclarationStatementSyntax && !statement.DescendantNodes().OfType<AwaitExpressionSyntax>().Any();

    bool AlwaysBlocked(SyntaxNode node) =>
        node != null && (_ranges.Any(r => r.Node == node) || node is IfStatementSyntax { Else: { } other } s && AlwaysBlocked(s.Statement) && AlwaysBlocked(other.Statement));

    // True when a caller cannot use the member at all without the blocker. An early return or throw
    // ahead of the blocker keeps it callable.
    bool MustHit(SyntaxNode body)
    {
        if (body is not BlockSyntax block || AlwaysBlocked(body)) return true;
        foreach (var statement in block.Statements.Where(s => s is not LocalFunctionStatementSyntax))
        {
            if (AlwaysBlocked(statement)) return true;
            if (statement is TryStatementSyntax t) return MustHit(t.Block);
            if (statement.DescendantNodesAndSelf(n => n is not LambdaExpressionSyntax).Any(n => n is ReturnStatementSyntax or ThrowStatementSyntax or YieldStatementSyntax)) return false;
        }
        return false;
    }

    Hit Find(SyntaxNode node, bool intoLambdas)
    {
        foreach (var n in node.DescendantNodesAndSelf(d => intoLambdas || d is not LambdaExpressionSyntax))
        {
            switch (n)
            {
                case BaseObjectCreationExpressionSyntax created:
                {
                    var name = created is ObjectCreationExpressionSyntax o ? SimpleName(o.Type) : TargetType(created);
                    if (name == null) break;
                    var arguments = created.ArgumentList;
                    foreach (var b in catalogue.Blockers)
                    {
                        if (b.New != null && Regex.IsMatch(name, b.New) && (!b.NoArgsOnly || (arguments?.Arguments.Count ?? 0) == 0)) return At(b.Id, created);
                        if (b.NewDbContextWithConnection && (_dbContexts.Contains(name) || Regex.IsMatch(name, "Context$"))
                            && Regex.IsMatch(arguments?.ToString() ?? "", "connection", RegexOptions.IgnoreCase)) return At(b.Id, created);
                    }
                    break;
                }
                case InvocationExpressionSyntax call:
                {
                    var text = Regex.Replace(call.Expression.ToString(), @"\s+|<[^<>]*>", "");
                    // Also match without a namespace written in front: Base.Helpers.RedisCacheFactory.Get(...)
                    var tail = string.Join(".", text.Split('.').TakeLast(2));
                    foreach (var b in catalogue.Blockers)
                        if (b.Call != null && (Regex.IsMatch(text, b.Call) || Regex.IsMatch(tail, b.Call))
                            && (!b.OnJoinedQuery || IsJoinedQuery(call))
                            && (!b.NoArgsOnly || call.ArgumentList.Arguments.Count == 0)) return At(b.Id, call);
                    break;
                }
                case IdentifierNameSyntax id when IsOwnMember(id):
                    if (_blockedMembers.TryGetValue(_type + "." + id.Identifier.Text, out var hit)) return hit with { Via = id.Identifier.Text };
                    break;
            }
        }
        return null;
    }

    bool IsOwnMember(IdentifierNameSyntax id) => _typeMembers.Contains(id.Identifier.Text) && id.Parent switch
    {
        MemberAccessExpressionSyntax m when m.Name == id => m.Expression is ThisExpressionSyntax,
        MemberBindingExpressionSyntax or NameColonSyntax or NameEqualsSyntax => false,
        AssignmentExpressionSyntax a when a.Left == id && a.Parent is InitializerExpressionSyntax => false,
        InvocationExpressionSyntax or AssignmentExpressionSyntax or ArgumentSyntax or MemberAccessExpressionSyntax or AwaitExpressionSyntax
            or ReturnStatementSyntax or ArrowExpressionClauseSyntax or EqualsValueClauseSyntax or ConditionalAccessExpressionSyntax => true,
        _ => false
    };

    static bool IsJoinedQuery(InvocationExpressionSyntax call)
    {
        if (call.Expression is not MemberAccessExpressionSyntax { Expression: var query }) return false;
        if (HasJoin(query)) return true;
        var source = query.DescendantNodesAndSelf().OfType<IdentifierNameSyntax>().First().Identifier.Text;
        return call.Ancestors().OfType<MemberDeclarationSyntax>().First().DescendantNodes().Any(n => n switch
        {
            VariableDeclaratorSyntax v => v.Identifier.Text == source && v.Initializer != null && HasJoin(v.Initializer),
            AssignmentExpressionSyntax a => a.Left.ToString() == source && HasJoin(a.Right),
            _ => false
        });

        static bool HasJoin(SyntaxNode n) => n.DescendantNodesAndSelf().Any(x =>
            x is JoinClauseSyntax || x is MemberAccessExpressionSyntax { Name.Identifier.Text: "Join" or "GroupJoin" or "SelectMany" });
    }

    static Hit At(string id, SyntaxNode node) => new(id, Line(node), Snippet(node), null);

    static string TargetType(SyntaxNode node) =>
        node.Parent?.Parent?.Parent is VariableDeclarationSyntax v ? SimpleName(v.Type) : null;

    static IEnumerable<string> MemberNames(MemberDeclarationSyntax member) => member switch
    {
        MethodDeclarationSyntax m => [m.Identifier.Text],
        PropertyDeclarationSyntax p => [p.Identifier.Text],
        _ => []
    };

    static IEnumerable<(string Name, SyntaxNode Body, bool IsStatic)> Bodies(MemberDeclarationSyntax member)
    {
        var isStatic = member.Modifiers.Any(SyntaxKind.StaticKeyword);
        switch (member)
        {
            case BaseMethodDeclarationSyntax m when m.Body != null || m.ExpressionBody != null:
                var name = m switch { MethodDeclarationSyntax x => x.Identifier.Text, ConstructorDeclarationSyntax c => c.Identifier.Text, _ => "operator" };
                yield return (name, (SyntaxNode)m.Body ?? m.ExpressionBody, isStatic);
                break;
            case PropertyDeclarationSyntax { ExpressionBody: { } e } p:
                yield return (p.Identifier.Text, e, isStatic);
                break;
            case BasePropertyDeclarationSyntax { AccessorList: { } list }:
                foreach (var a in list.Accessors.Where(a => a.Body != null || a.ExpressionBody != null))
                    yield return ((member as PropertyDeclarationSyntax)?.Identifier.Text ?? "this[]", (SyntaxNode)a.Body ?? a.ExpressionBody, isStatic);
                break;
        }
    }

    static string FullName(TypeDeclarationSyntax type) =>
        string.Join(".", type.AncestorsAndSelf().Reverse().Select(n => n switch
        {
            BaseNamespaceDeclarationSyntax ns => ns.Name.ToString(),
            TypeDeclarationSyntax t => t.Identifier.Text,
            _ => null
        }).Where(x => x != null));

    static string SimpleName(TypeSyntax type) => type switch
    {
        QualifiedNameSyntax q => q.Right.Identifier.Text,
        AliasQualifiedNameSyntax a => a.Name.Identifier.Text,
        SimpleNameSyntax s => s.Identifier.Text,
        NullableTypeSyntax n => SimpleName(n.ElementType),
        _ => type?.ToString() ?? ""
    };

    static string Summary(MemberDeclarationSyntax member)
    {
        var text = string.Concat(member.GetLeadingTrivia().Where(t => t.HasStructure).Select(t => t.GetStructure().ToString()));
        var m = Regex.Match(text, "<summary>(.*?)</summary>", RegexOptions.Singleline);
        var clean = Regex.Replace(Regex.Replace(m.Groups[1].Value, @"^\s*///", "", RegexOptions.Multiline), @"<[^>]+>|\s+", " ").Trim();
        return clean.Length == 0 ? null : Regex.Replace(clean, " +", " ");
    }

    static string Snippet(SyntaxNode node)
    {
        var text = Regex.Replace(node.ToString(), @"\s+", " ").Trim();
        return text.Length > 140 ? text[..140] + "..." : text;
    }

    static int Line(SyntaxNode node) => node.GetLocation().GetLineSpan().StartLinePosition.Line + 1;
    static int EndLine(SyntaxNode node) => node.GetLocation().GetLineSpan().EndLinePosition.Line + 1;
}
