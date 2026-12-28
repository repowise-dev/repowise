package kotlin.coroutines

interface CoroutineContext {
    operator fun plus(context: CoroutineContext): CoroutineContext
}

interface Continuation<in T> {
    val context: CoroutineContext
}

fun <T> Continuation<T>.resume(value: T)
fun <T> Continuation<T>.resumeWithException(exception: Throwable)
fun <T> suspendCoroutine(block: (Continuation<T>) -> Unit): T
