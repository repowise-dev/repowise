using System.Globalization;

namespace D1.Services;

public sealed partial class Ledger
{
    public object Post(string account, string amount)
    {
        if (RwFault.On("D1F007"))
        {
            try
            {
                ParseAmount("D1F007");
            }
            catch (FormatException ex)
            {
                throw new InvalidOperationException("D1F007: posting rejected for " + account, ex);
            }
        }
        var value = ParseAmount(amount);
        _entries.Add(value);
        return new { account, amount = value, balance = Balance() };
    }

    private static decimal ParseAmount(string text)
    {
        return decimal.Parse(text, CultureInfo.InvariantCulture);
    }
}
