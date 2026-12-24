namespace App;

public class Pricing
{
    public int Total(int amount)
    {
        return Round(amount);
    }

    private int Round(int amount)
    {
        return amount / 10 * 10;
    }

    private int OldDiscount(int amount)
    {
        // return Discount(amount);
        return amount - 5;
    }

    [Obsolete]
    private int Hook(int amount)
    {
        return amount;
    }

    private void Wired()
    {
        Changed += Wired2;
    }

    private void Wired2(object sender, EventArgs e)
    {
    }

    public event EventHandler Changed;
}

public class Ledger
{
    private readonly Pricing _pricing = new Pricing();

    public int Sum(int amount)
    {
        return _pricing?.Total(amount) ?? 0 + Ledger.Fee(amount) + this.Tax(amount);
    }

    private static int Fee(int amount)
    {
        return 1;
    }

    private int Tax(int amount)
    {
        return 2;
    }

    private int Total(int amount)
    {
        return 3;
    }
}
