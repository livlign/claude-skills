namespace App;

public class Middleware
{
    public async Task Clear(string key)
    {
        var db = Base.Infrastructure.ServiceHelper.RedisCacheFactoryV2<RedisTeamApi2>.GetDataBase(0);
        await db.KeyDeleteAsync(key);
    }
}

public class Startup
{
    public Startup()
    {
        var settings = ConfigSetting.Config();
        Name = settings.Name;
    }

    public string Name { get; }

    public static string Local()
    {
        var settings = ConfigSetting.Config(basePath: "x", excludeSensitiveConfig: true);
        return settings.Name;
    }
}
