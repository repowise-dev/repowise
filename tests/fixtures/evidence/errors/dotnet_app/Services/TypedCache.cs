namespace D1.Services;

public sealed class TypedCache
{
    private readonly Dictionary<string, object> _values = new()
    {
        ["visits"] = 42,
        ["motd"] = "hello",
    };

    public T Get<T>(string key, T fallback)
    {
        return _values.TryGetValue(key, out var v) ? Coerce(v, fallback) : fallback;
    }

    private static T Coerce<T>(object value, T fallback)
    {
        if (RwFault.On("D1F008"))
        {
            throw new InvalidCastException("D1F008: cached value is not " + typeof(T).Name);
        }
        if (value is T t)
        {
            return t;
        }
        return fallback;
    }
}
