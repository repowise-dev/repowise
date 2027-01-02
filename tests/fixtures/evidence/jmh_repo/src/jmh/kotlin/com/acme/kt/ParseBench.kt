package com.acme.kt

import org.openjdk.jmh.annotations.Benchmark

open class ParseBench {
    @Benchmark
    fun parse(): Int = 42
}
