namespace App;

public class OrderService
{
    private readonly IStore _store;
    public string Name { get; set; }

    public OrderService(IStore store)
    {
        _store = store;
    }

    public int Total(int a, int b)
    {
        if (a < 0) return 0;
        return a + b;
    }

    /// <summary>Remembers the order in the shared cache.</summary>
    public bool Remember(string id)
    {
        if (id == null)
        {
            return false;
        }
        var db = RedisCacheFactory.GetDatabase(1);
        db.Save(id);
        return true;
    }

    public void RememberAll(string id)
    {
        Remember(id);
    }

    public int Branchy(bool live)
    {
        var count = 0;
        if (live)
        {
            count = RedisCacheFactory.GetDatabase(1).Count();
            count++;
        }
        return count;
    }

    private object Open() => RedisCacheFactory.GetDatabase(2);

    public object Wrapper()
    {
        return Open();
    }
}
