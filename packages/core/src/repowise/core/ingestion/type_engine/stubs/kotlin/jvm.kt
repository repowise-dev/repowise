package kotlin.jvm

import java.lang.Class
import kotlin.reflect.KClass

val <T> KClass<T>.java: Class<T>
val <T> KClass<T>.javaObjectType: Class<T>
val <T> T.javaClass: Class<T>
val <T> Class<T>.kotlin: KClass<T>
