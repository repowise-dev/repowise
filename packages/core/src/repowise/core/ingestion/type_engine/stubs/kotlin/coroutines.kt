package kotlinx.coroutines

import kotlin.coroutines.CoroutineContext

interface CoroutineScope {
    val coroutineContext: CoroutineContext
}

interface Job : CoroutineContext {
    val isActive: Boolean
    val isCompleted: Boolean
    val isCancelled: Boolean
    fun start(): Boolean
    fun cancel(cause: Any? = null)
    fun join()
    fun invokeOnCompletion(handler: (Throwable?) -> Unit): DisposableHandle
}

interface Deferred<out T> : Job {
    fun await(): T
    fun getCompleted(): T
}

interface CompletableDeferred<T> : Deferred<T> {
    fun complete(value: T): Boolean
    fun completeExceptionally(exception: Throwable): Boolean
}

interface CancellableContinuation<in T> {
    val isActive: Boolean
    fun cancel(cause: Throwable? = null): Boolean
    fun invokeOnCancellation(handler: (Throwable?) -> Unit)
}

abstract class CoroutineDispatcher : CoroutineContext

object Dispatchers {
    val Default: CoroutineDispatcher
    val IO: CoroutineDispatcher
    val Main: CoroutineDispatcher
    val Unconfined: CoroutineDispatcher
}

object GlobalScope : CoroutineScope

fun CoroutineScope(context: CoroutineContext): CoroutineScope
fun MainScope(): CoroutineScope
fun Job(parent: Job? = null): Job
fun SupervisorJob(parent: Job? = null): Job
fun <T> CompletableDeferred(value: Any? = null): CompletableDeferred<T>
fun CoroutineScope.launch(context: CoroutineContext = 0, start: Any? = null, block: CoroutineScope.() -> Unit): Job
fun <T> CoroutineScope.async(context: CoroutineContext = 0, start: Any? = null, block: CoroutineScope.() -> T): Deferred<T>
fun <T> runBlocking(context: CoroutineContext = 0, block: CoroutineScope.() -> T): T
fun <T> withContext(context: CoroutineContext, block: CoroutineScope.() -> T): T
fun <T> coroutineScope(block: CoroutineScope.() -> T): T
fun <T> supervisorScope(block: CoroutineScope.() -> T): T
fun <T> withTimeout(timeMillis: Any, block: CoroutineScope.() -> T): T
fun <T> withTimeoutOrNull(timeMillis: Any, block: CoroutineScope.() -> T): T?
fun <T> suspendCancellableCoroutine(block: (CancellableContinuation<T>) -> Unit): T
fun delay(timeMillis: Any)
fun yield()
fun CoroutineScope.cancel(cause: Any? = null)
fun CoroutineScope.ensureActive()
val CoroutineScope.isActive: Boolean
fun <T> Collection<Deferred<T>>.awaitAll(): List<T>
fun Collection<Job>.joinAll()
fun Job.cancelAndJoin()
fun Job.cancelChildren(cause: Any? = null)
