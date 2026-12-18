namespace D1;

/// <summary>Planted-fault switch: a fault fires only while /tmp/rw_fault names it.</summary>
public static class RwFault
{
    private const string TriggerFile = "/tmp/rw_fault";

    public static bool On(string id)
    {
        try
        {
            return File.Exists(TriggerFile) && File.ReadAllText(TriggerFile).Trim() == id;
        }
        catch (IOException)
        {
            return false;
        }
    }
}
