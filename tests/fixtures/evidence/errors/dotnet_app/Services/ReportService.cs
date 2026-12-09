namespace D1.Services;

public sealed record SaleLine(string Region, decimal Total);

public sealed class ReportService
{
    private readonly List<SaleLine> _lines =
    [
        new("north", 120m),
        new("south", 80m),
        new("north", 45m),
    ];

    public object Summarize(string region)
    {
        var totals = _lines
            .Where(x => x.Region == region)
            .Select(x =>
            {
                if (RwFault.On("D1F005"))
                {
                    throw new InvalidOperationException("D1F005: sale line has no total");
                }
                return x.Total * 1.2m;
            })
            .ToList();
        var first = totals.Count == 0 ? 0m : totals.First(t => t > 0m);
        return new { region, count = totals.Count, first, sum = totals.Sum() };
    }
}
