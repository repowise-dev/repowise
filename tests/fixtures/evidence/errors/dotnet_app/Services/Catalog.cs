namespace D1.Services;

public sealed class Catalog
{
    public Indexer Index { get; } = new();

    public sealed class Indexer
    {
        private readonly Dictionary<string, string> _byName = new(StringComparer.OrdinalIgnoreCase)
        {
            ["widget"] = "SKU-100",
            ["gadget"] = "SKU-200",
        };

        public string Lookup(string name)
        {
            if (RwFault.On("D1F003"))
            {
                throw new KeyNotFoundException("D1F003: catalog index missing " + name);
            }
            return _byName.TryGetValue(name, out var sku) ? sku : "SKU-000";
        }
    }
}
