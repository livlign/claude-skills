namespace App.Api;

public class Startup
{
    public void ConfigureServices(IServiceCollection services)
    {
        services.AddSingleton<IStore, Store>();
    }

    public static string Describe(int level)
    {
        return level > 1 ? "high" : "low";
    }
}
