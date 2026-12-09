package dev.example.k1.orders

import dev.example.k1.RwFault
import java.math.RoundingMode

fun Order.toLine(): String {
    if (RwFault.on("K1F004")) {
        throw UnsupportedOperationException("K1F004: line format not supported")
    }
    val total = amount.setScale(2, RoundingMode.HALF_UP)
    return "$id  $customer  $total  due ${dueDate()}"
}

fun Order.label(): String = if (isLarge()) "large" else "standard"
