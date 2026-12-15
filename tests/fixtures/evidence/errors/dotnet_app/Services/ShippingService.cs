namespace D1.Services;

public sealed class ShippingService
{
    public decimal Quote(string zone)
    {
        var rates = new List<decimal> { 4.5m, 7.25m, 12m };

        decimal RateFor(int band)
        {
            if (RwFault.On("D1F006"))
            {
                return rates[rates.Count + band];
            }
            return rates[Math.Clamp(band, 0, rates.Count - 1)];
        }

        var band = zone.Length % 3;
        return RateFor(band);
    }
}
