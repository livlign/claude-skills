namespace App;

public class LockHelper
{
    private static readonly object Factory = RedLockFactory.Create("x");
    private static readonly Lazy<object> Client = new(() => new HttpClient());

    public string Key(string id)
    {
        return "lock:" + id;
    }
}

public class SafeLazy
{
    private static readonly Lazy<HttpClient> Client = new(() => new HttpClient());

    public string Key(string id)
    {
        return "lazy:" + id;
    }
}
