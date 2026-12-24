namespace App;

public class BulkService(Db db)
{
    public async Task Joined(int studio)
    {
        var users = (from u in db.Users join e in db.Employment on u.Id equals e.UserId where e.Studio == studio select u);

        await users.BatchUpdate(u => new User { Active = false });
    }

    public async Task Simple(int role)
    {
        await db.Permissions.Where(p => p.Role == role).BatchDelete();
    }

    public async Task Either(bool on)
    {
        if (on)
        {
            RedisCacheFactory.GetDatabase(1).Save("on");
        }
        else
        {
            RedisCacheFactory.GetDatabase(1).Save("off");
        }
    }

    public async Task SaveThenEither(bool on)
    {
        db.Save(on);
        await Either(on);
        db.Done();
    }

    public async Task LoadThenCache(int id)
    {
        var user = await db.Find(id);
        RedisCacheFactory.GetDatabase(1).Save(user);
    }
}
