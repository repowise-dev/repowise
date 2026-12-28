package io.kotest.assertions.throwables

fun <T : Throwable> shouldThrow(block: () -> Any?): T
fun <T : Throwable> shouldThrowExactly(block: () -> Any?): T
fun shouldThrowAny(block: () -> Any?): Throwable
