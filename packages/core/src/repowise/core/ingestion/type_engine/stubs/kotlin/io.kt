package kotlin.io

interface Closeable : AutoCloseable

fun println(message: Any? = null)
fun print(message: Any?)
fun readLine(): String?
fun readln(): String
fun readlnOrNull(): String?
