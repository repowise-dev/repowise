namespace D1.Services;

public sealed class InventoryService
{
    public async Task<int> CheckStockAsync(string sku)
    {
        await Task.Delay(5);
        if (RwFault.On("D1F004"))
        {
            throw new TimeoutException("D1F004: inventory backend timed out");
        }
        var stock = sku.Length * 3;
        return stock;
    }
}
