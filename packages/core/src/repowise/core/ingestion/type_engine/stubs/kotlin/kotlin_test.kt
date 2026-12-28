package kotlin.test

import kotlin.reflect.KClass

fun <T : Any> assertNotNull(actual: T?, message: String? = null): T
fun <T : Any> assertNotNull(actual: T?, message: String? = null, block: (T) -> Unit)
fun <T> assertIs(value: Any?, message: String? = null): T
fun assertFails(block: () -> Unit): Throwable
fun assertFails(message: String?, block: () -> Unit): Throwable
fun <T : Throwable> assertFailsWith(message: String? = null, block: () -> Unit): T
fun <T : Throwable> assertFailsWith(exceptionClass: KClass<T>, block: () -> Unit): T
fun <T : Throwable> assertFailsWith(exceptionClass: KClass<T>, message: String?, block: () -> Unit): T
