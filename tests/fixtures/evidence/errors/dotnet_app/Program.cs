using D1;
using D1.Models;
using D1.Services;
using D1.Text;
using OpenTelemetry.Logs;
using OpenTelemetry.Resources;
using OpenTelemetry.Trace;

var builder = WebApplication.CreateBuilder(args);

// Error monitoring: Sentry when SENTRY_DSN is set, OpenTelemetry when an OTLP endpoint is set.
var sentryDsn = Environment.GetEnvironmentVariable("SENTRY_DSN");
if (!string.IsNullOrEmpty(sentryDsn))
{
    builder.WebHost.UseSentry(o =>
    {
        o.Dsn = sentryDsn;
        o.Release = Environment.GetEnvironmentVariable("SENTRY_RELEASE");
        o.Environment = Environment.GetEnvironmentVariable("SENTRY_ENVIRONMENT") ?? "production";
    });
}

if (!string.IsNullOrEmpty(Environment.GetEnvironmentVariable("OTEL_EXPORTER_OTLP_ENDPOINT")))
{
    builder.Services.AddOpenTelemetry()
        .ConfigureResource(r => r.AddService("d1"))
        .WithTracing(t => t
            .AddAspNetCoreInstrumentation(o => o.RecordException = true)
            .AddOtlpExporter());
    builder.Logging.AddOpenTelemetry(o =>
    {
        o.IncludeFormattedMessage = true;
        o.AddOtlpExporter();
    });
}

builder.Services.AddSingleton<OrderService>();
builder.Services.AddSingleton<InventoryService>();
builder.Services.AddSingleton<ReportService>();
builder.Services.AddSingleton<ShippingService>();
builder.Services.AddSingleton<Ledger>();
builder.Services.AddSingleton<TypedCache>();
builder.Services.AddSingleton<Catalog>();

var app = builder.Build();

app.MapGet("/health", () => Results.Ok(new { status = "ok" }));

app.MapGet("/orders/{id}", (int id, OrderService orders) => Results.Ok(orders.GetOrder(id)));

app.MapPost("/orders/{id}/cancel", (int id, OrderService orders) => Results.Ok(orders.Cancel(id)));

app.MapGet("/quotes/{sku}", (string sku) => Results.Ok(new { sku, price = PriceMath.Quote(sku) }));

app.MapGet("/catalog/{name}", (string name, Catalog catalog) => Results.Ok(new { name, sku = catalog.Index.Lookup(name) }));

app.MapGet("/stock/{sku}", async (string sku, InventoryService inventory) =>
    Results.Ok(new { sku, stock = await inventory.CheckStockAsync(sku) }));

app.MapGet("/reports/{region}", (string region, ReportService reports) => Results.Ok(reports.Summarize(region)));

app.MapGet("/shipping/{zone}", (string zone, ShippingService shipping) => Results.Ok(new { zone, rate = shipping.Quote(zone) }));

app.MapPost("/ledger/{account}", (string account, PostingRequest req, Ledger ledger) => Results.Ok(ledger.Post(account, req.Amount)));

app.MapGet("/cache/{key}", (string key, TypedCache cache) => Results.Ok(new { key, value = cache.Get(key, 0) }));

app.MapPost("/slugs", (SlugRequest req) => Results.Ok(new { slug = req.Title.ToSlug() }));

app.MapGet("/prices/{amount}", (decimal amount) => Results.Ok(new { display = new Money(amount, "EUR").Display }));

app.MapGet("/status/{component}", (string component) =>
{
    var checkedAt = DateTime.UtcNow;
    if (RwFault.On("D1F011"))
    {
        throw new InvalidOperationException("D1F011: status probe failed for " + component);
    }
    return Results.Ok(new { component, healthy = true, checkedAt });
});

app.Run();

public sealed record PostingRequest(string Amount);

public sealed record SlugRequest(string Title);
