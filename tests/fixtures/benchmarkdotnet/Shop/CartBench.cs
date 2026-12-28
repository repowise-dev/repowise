using BenchmarkDotNet.Attributes;

namespace Shop;

[MemoryDiagnoser]
public class CartBench
{
    private readonly Cart _cart = new();

    [Benchmark(Baseline = true)]
    public decimal Total() => _cart.Total();

    [Benchmark]
    public int Count() => _cart.Count();
}
