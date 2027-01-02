package com.acme;

import org.openjdk.jmh.annotations.*;

@State(Scope.Benchmark)
public class CartBench {
    @Param({"10", "1000"})
    int size;

    @Param({"a", "b"})
    String kind;

    @Benchmark
    public long total() {
        return size;
    }

    @Benchmark
    public long totalWithParams() {
        return size + kind.length();
    }

    public static class Nested {
        @Benchmark
        public int inner() {
            return 1;
        }
    }
}
