using System.Reflection;

namespace App.Tests;

public class PricingTests
{
    public void OldDiscount_TakesFive()
    {
        var method = typeof(Pricing).GetMethod("OldDiscount", BindingFlags.NonPublic | BindingFlags.Instance);
        method.Invoke(new Pricing(), new object[] { 10 });
    }

    public void Round_ByName()
    {
        typeof(Pricing)
            .GetMethod(nameof(Pricing.Total),
                BindingFlags.NonPublic | BindingFlags.Instance);
    }

    public void Total_Public()
    {
        typeof(Pricing).GetMethod("Total");
        typeof(Pricing).GetField("_rate", BindingFlags.NonPublic | BindingFlags.Instance);
    }
}
