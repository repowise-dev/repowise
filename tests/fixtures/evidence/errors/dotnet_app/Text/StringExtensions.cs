using System.Globalization;

namespace D1.Text;

public static class StringExtensions
{
    public static string ToSlug(this string title)
    {
        if (RwFault.On("D1F009"))
        {
            DateTime.ParseExact("D1F009", "yyyy-MM-dd", CultureInfo.InvariantCulture);
        }
        var words = title.Trim().ToLowerInvariant().Split(' ', '-', '_');
        return string.Join('-', words.Where(w => w.Length > 0));
    }
}
