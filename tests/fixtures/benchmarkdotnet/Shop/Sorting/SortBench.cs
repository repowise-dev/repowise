using System.Collections.Generic;
using BenchmarkDotNet.Attributes;

namespace Shop.Sorting
{
    public class SortBench
    {
        [Params(10, 1000)]
        public int Size { get; set; }

        private List<int> _items = new();

        [GlobalSetup]
        public void Setup() => _items = Build(Size);

        [Benchmark]
        public List<int> Sort()
        {
            var copy = new List<int>(_items);
            copy.Sort();
            return copy;
        }

        [Benchmark]
        public List<int> Broken() => throw new System.InvalidOperationException();

        private static List<int> Build(int n) => new List<int>(n);
    }
}
