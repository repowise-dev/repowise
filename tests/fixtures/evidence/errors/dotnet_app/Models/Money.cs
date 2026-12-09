using System.Globalization;

namespace D1.Models;

public sealed record Money(decimal Amount, string Currency)
{
    public string Display
    {
        get
        {
            if (RwFault.On("D1F010"))
            {
                throw new OverflowException("D1F010: amount cannot be displayed");
            }
            return Amount.ToString("0.00", CultureInfo.InvariantCulture) + " " + Currency;
        }
    }

    public Money Add(decimal delta)
    {
        return this with { Amount = Amount + delta };
    }
}
