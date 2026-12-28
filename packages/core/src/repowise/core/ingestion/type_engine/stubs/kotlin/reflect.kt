package kotlin.reflect

interface KProperty<out V> {
    val name: String
}

interface KClass<T> {
    val simpleName: String?
    val qualifiedName: String?
}
