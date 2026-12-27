package kotlinx.coroutines.flow

import kotlin.coroutines.CoroutineContext
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job

fun interface FlowCollector<in T> {
    fun emit(value: T)
}

interface Flow<out T> {
    fun collect(collector: FlowCollector<T>)
}

interface SharedFlow<out T> : Flow<T> {
    val replayCache: List<T>
}

interface StateFlow<out T> : SharedFlow<T> {
    val value: T
}

interface MutableSharedFlow<T> : SharedFlow<T>, FlowCollector<T> {
    val subscriptionCount: StateFlow<Int>
    fun tryEmit(value: T): Boolean
    fun resetReplayCache()
}

interface MutableStateFlow<T> : StateFlow<T>, MutableSharedFlow<T> {
    var value: T
    fun compareAndSet(expect: T, update: T): Boolean
}

fun <T> MutableStateFlow(value: T): MutableStateFlow<T>
fun <T> MutableSharedFlow(replay: Int = 0, extraBufferCapacity: Int = 0, onBufferOverflow: Any? = null): MutableSharedFlow<T>
fun <T> MutableStateFlow<T>.update(function: (T) -> T)
fun <T> MutableStateFlow<T>.getAndUpdate(function: (T) -> T): T
fun <T> MutableStateFlow<T>.updateAndGet(function: (T) -> T): T
fun <T> MutableStateFlow<T>.asStateFlow(): StateFlow<T>
fun <T> MutableSharedFlow<T>.asSharedFlow(): SharedFlow<T>
fun <T> flow(block: FlowCollector<T>.() -> Unit): Flow<T>
fun <T> flowOf(vararg elements: T): Flow<T>
fun <T> emptyFlow(): Flow<T>
fun <T> Iterable<T>.asFlow(): Flow<T>
fun <T, R> Flow<T>.map(transform: (T) -> R): Flow<R>
fun <T, R> Flow<T>.mapNotNull(transform: (T) -> R?): Flow<R>
fun <T, R> Flow<T>.mapLatest(transform: (T) -> R): Flow<R>
fun <T, R> Flow<T>.flatMapLatest(transform: (T) -> Flow<R>): Flow<R>
fun <T, R> Flow<T>.flatMapConcat(transform: (T) -> Flow<R>): Flow<R>
fun <T, R> Flow<T>.flatMapMerge(concurrency: Int = 0, transform: (T) -> Flow<R>): Flow<R>
fun <T, R> Flow<T>.transform(transform: FlowCollector<R>.(T) -> Unit): Flow<R>
fun <T> Flow<T>.filter(predicate: (T) -> Boolean): Flow<T>
fun <T> Flow<T>.filterNot(predicate: (T) -> Boolean): Flow<T>
fun <T> Flow<T?>.filterNotNull(): Flow<T>
fun <R> Flow<*>.filterIsInstance(): Flow<R>
fun <T> Flow<T>.onEach(action: (T) -> Unit): Flow<T>
fun <T> Flow<T>.onStart(action: FlowCollector<T>.() -> Unit): Flow<T>
fun <T> Flow<T>.onCompletion(action: FlowCollector<T>.(Throwable?) -> Unit): Flow<T>
fun <T> Flow<T>.catch(action: FlowCollector<T>.(Throwable) -> Unit): Flow<T>
fun <T> Flow<T>.distinctUntilChanged(areEquivalent: (T, T) -> Boolean = {}): Flow<T>
fun <T> Flow<T>.debounce(timeoutMillis: Any): Flow<T>
fun <T> Flow<T>.take(count: Int): Flow<T>
fun <T> Flow<T>.drop(count: Int): Flow<T>
fun <T> Flow<T>.takeWhile(predicate: (T) -> Boolean): Flow<T>
fun <T> Flow<T>.conflate(): Flow<T>
fun <T> Flow<T>.buffer(capacity: Int = 0, onBufferOverflow: Any? = null): Flow<T>
fun <T> Flow<T>.flowOn(context: CoroutineContext): Flow<T>
fun <T> Flow<T>.launchIn(scope: CoroutineScope): Job
fun <T> Flow<T>.stateIn(scope: CoroutineScope, started: SharingStarted, initialValue: T): StateFlow<T>
fun <T> Flow<T>.shareIn(scope: CoroutineScope, started: SharingStarted, replay: Int = 0): SharedFlow<T>
fun <T> Flow<T>.collect(collector: (T) -> Unit)
fun <T> Flow<T>.collectLatest(action: (T) -> Unit)
fun <T> Flow<T>.first(predicate: (T) -> Boolean = {}): T
fun <T> Flow<T>.firstOrNull(predicate: (T) -> Boolean = {}): T?
fun <T> Flow<T>.single(): T
fun <T> Flow<T>.toList(destination: Any? = null): List<T>
fun <T, R> Flow<T>.fold(initial: R, operation: (R, T) -> R): R
fun <T, R> Flow<T>.scan(initial: R, operation: (R, T) -> R): Flow<R>
fun <A, B, R> Flow<A>.combine(flow: Flow<B>, transform: (A, B) -> R): Flow<R>
fun <A, B, R> Flow<A>.zip(other: Flow<B>, transform: (A, B) -> R): Flow<R>
fun <A, B, R> combine(flow: Flow<A>, flow2: Flow<B>, transform: (A, B) -> R): Flow<R>
fun <A, B, C, R> combine(flow: Flow<A>, flow2: Flow<B>, flow3: Flow<C>, transform: (A, B, C) -> R): Flow<R>
fun <A, B, C, D, R> combine(flow: Flow<A>, flow2: Flow<B>, flow3: Flow<C>, flow4: Flow<D>, transform: (A, B, C, D) -> R): Flow<R>
fun <A, B, C, D, E, R> combine(flow: Flow<A>, flow2: Flow<B>, flow3: Flow<C>, flow4: Flow<D>, flow5: Flow<E>, transform: (A, B, C, D, E) -> R): Flow<R>
fun <T> merge(vararg flows: Flow<T>): Flow<T>

interface SharingStarted {
    companion object {
        val Eagerly: SharingStarted
        val Lazily: SharingStarted
        fun WhileSubscribed(stopTimeoutMillis: Any = 0, replayExpirationMillis: Any = 0): SharingStarted
    }
}
