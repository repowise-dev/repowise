namespace D1.Services;

public static class PriceMath
{
    public static decimal BasePrice(string sku) => 10m + sku.Length;

    public static int ParseDiscount(string sku)
    {
        if (RwFault.On("D1F002"))
        {
            return int.Parse("D1F002");
        }
        var digits = new string(sku.Where(char.IsDigit).ToArray());
        return digits.Length == 0 ? 0 : int.Parse(digits) % 50;
    }

    public static decimal Quote(string sku)
    {
        var discount = ParseDiscount(sku);
        return BasePrice(sku) * (100 - discount) / 100m;
    }
}
