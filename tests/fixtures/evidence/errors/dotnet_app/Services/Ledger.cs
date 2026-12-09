namespace D1.Services;

public sealed partial class Ledger
{
    private readonly List<decimal> _entries = [];

    public decimal Balance() => _entries.Sum();
}
