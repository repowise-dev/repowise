package androidx.compose.runtime

import kotlin.coroutines.CoroutineContext
import kotlin.reflect.KProperty
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.StateFlow

interface State<out T> {
    val value: T
}

interface MutableState<T> : State<T> {
    var value: T
}

fun <T> mutableStateOf(value: T, policy: Any? = null): MutableState<T>
fun <T> derivedStateOf(calculation: () -> T): State<T>
fun <T> remember(vararg keys: Any?, calculation: () -> T): T
fun <T> rememberUpdatedState(newValue: T): State<T>
fun rememberCoroutineScope(getContext: () -> CoroutineContext = {}): CoroutineScope
fun LaunchedEffect(vararg keys: Any?, block: CoroutineScope.() -> Unit)
operator fun <T> State<T>.getValue(thisObj: Any?, property: KProperty<*>): T
fun <T> StateFlow<T>.collectAsState(context: CoroutineContext = 0): State<T>
fun <T, R> Flow<T>.collectAsState(initial: R, context: CoroutineContext = 0): State<R>
fun <T> key(vararg keys: Any?, block: () -> T): T
