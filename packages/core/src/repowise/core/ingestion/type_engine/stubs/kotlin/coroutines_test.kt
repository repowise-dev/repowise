package kotlinx.coroutines.test

import kotlin.coroutines.CoroutineContext
import kotlinx.coroutines.CoroutineScope

class TestScope : CoroutineScope {
    val testScheduler: TestCoroutineScheduler
    val backgroundScope: CoroutineScope
}

class TestCoroutineScheduler

fun runTest(context: CoroutineContext = 0, timeout: Any = 0, testBody: TestScope.() -> Unit)
fun TestScope.runTest(timeout: Any = 0, testBody: TestScope.() -> Unit)
fun TestScope.advanceUntilIdle()
fun TestScope.runCurrent()
fun TestScope.advanceTimeBy(delayTimeMillis: Any)
