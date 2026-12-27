package org.mockito.kotlin

fun <T : Any> mock(
    extraInterfaces: Any? = null,
    name: String? = null,
    spiedInstance: Any? = null,
    defaultAnswer: Any? = null,
    serializable: Boolean = false
): T
fun <T : Any> spy(): T
fun <T : Any> spy(value: T): T
fun <T> verify(mock: T): T
fun <T> verify(mock: T, mode: Any): T
