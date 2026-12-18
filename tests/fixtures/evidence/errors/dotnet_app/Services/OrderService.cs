namespace D1.Services;

public sealed class OrderService
{
    private readonly Dictionary<int, string> _orders = new()
    {
        [1] = "open",
        [2] = "shipped",
        [3] = "open",
    };

    public object GetOrder(int id)
    {
        if (RwFault.On("D1F001"))
        {
            throw new InvalidOperationException("D1F001: order store unavailable");
        }
        var status = _orders.TryGetValue(id, out var s) ? s : "unknown";
        return new { id, status };
    }

    public object Cancel(int id)
    {
        var previous = _orders.TryGetValue(id, out var s) ? s : "unknown";
        if (RwFault.On("D1F012"))
        {
            try
            {
                EnsureCancellable("shipped");
            }
            catch (ArgumentException ex)
            {
                throw new InvalidOperationException("D1F012: order cannot be cancelled", ex);
            }
        }
        if (previous == "open")
        {
            EnsureCancellable(previous);
            _orders[id] = "cancelled";
        }
        return new { id, previous, status = _orders.GetValueOrDefault(id, "unknown") };
    }

    private static void EnsureCancellable(string status)
    {
        if (status != "open")
        {
            throw new ArgumentException($"order is {status}", nameof(status));
        }
    }
}
