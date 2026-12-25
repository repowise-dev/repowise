package io.mockk

import kotlin.reflect.KClass

class MockKMatcherScope {
    fun <T> any(): T
    fun <T> eq(value: T, inverse: Boolean = false): T
    fun <T> match(matcher: (T) -> Boolean): T
    fun <T> capture(lst: CapturingSlot<T>): T
}

class MockKVerificationScope {
    fun <T> any(): T
    fun <T> eq(value: T, inverse: Boolean = false): T
    fun <T> match(matcher: (T) -> Boolean): T
    fun <T> withArg(captureBlock: (T) -> Unit): T
    fun <T> capture(lst: CapturingSlot<T>): T
}

class CapturingSlot<T> {
    val captured: T
    val isCaptured: Boolean
    fun clear()
}

class MockKAnswerScope<T> {
    fun <A> firstArg(): A
    fun <A> secondArg(): A
    fun <A> thirdArg(): A
    fun <A> lastArg(): A
    fun <A> arg(n: Int): A
    fun callOriginal(): T
}

class MockKStubScope<T> {
    infix fun returns(returnValue: T): MockKStubScope<T>
    infix fun returnsMany(values: List<T>): MockKStubScope<T>
    fun returnsMany(vararg values: T): MockKStubScope<T>
    infix fun answers(answer: MockKAnswerScope<T>.(Any) -> T): MockKStubScope<T>
    infix fun coAnswers(answer: MockKAnswerScope<T>.(Any) -> T): MockKStubScope<T>
    infix fun throws(ex: Throwable): MockKStubScope<T>
    infix fun andThen(returnValue: T): MockKStubScope<T>
}

infix fun <T> MockKStubScope<T>.just(runs: Any): MockKStubScope<T>

fun <T : Any> mockk(
    name: String? = null,
    relaxed: Boolean = false,
    vararg moreInterfaces: KClass<*>,
    relaxUnitFun: Boolean = false,
    block: T.() -> Unit = 0
): T
fun <T : Any> spyk(name: String? = null, vararg moreInterfaces: KClass<*>, recordPrivateCalls: Boolean = false, block: T.() -> Unit = 0): T
fun <T : Any> spyk(objToCopy: T, name: String? = null, vararg moreInterfaces: KClass<*>, recordPrivateCalls: Boolean = false, block: T.() -> Unit = 0): T
fun <T : Any> slot(): CapturingSlot<T>
fun <T> every(stubBlock: MockKMatcherScope.() -> T): MockKStubScope<T>
fun <T> coEvery(stubBlock: MockKMatcherScope.() -> T): MockKStubScope<T>
fun justRun(stubBlock: MockKMatcherScope.() -> Unit)
fun coJustRun(stubBlock: MockKMatcherScope.() -> Unit)
fun verify(ordering: Any = 0, inverse: Boolean = false, atLeast: Int = 1, atMost: Int = 1, exactly: Int = 1, timeout: Long = 0, verifyBlock: MockKVerificationScope.() -> Unit)
fun coVerify(ordering: Any = 0, inverse: Boolean = false, atLeast: Int = 1, atMost: Int = 1, exactly: Int = 1, timeout: Long = 0, verifyBlock: MockKVerificationScope.() -> Unit)
fun verifyOrder(inverse: Boolean = false, verifyBlock: MockKVerificationScope.() -> Unit)
fun verifySequence(inverse: Boolean = false, verifyBlock: MockKVerificationScope.() -> Unit)
