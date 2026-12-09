package dev.example.k1.orders

import dev.example.k1.RwFault
import org.springframework.stereotype.Service
import java.math.BigDecimal

@Service
class OrderService {

    private val orders = mapOf(
        "1" to Order("1", "acme", BigDecimal("120.50"), "2026-11-02"),
        "2" to Order("2", "globex", BigDecimal("1840.00"), "2026-11-15", 45),
        "3" to Order("3", "initech", BigDecimal("75.25"), "2026-12-01", 14),
    )

    fun findOrder(id: String): Order {
        if (RwFault.on("K1F002")) {
            "K1F002".toInt()
        }
        val key = id.trim()
        return orders[key] ?: throw NoSuchElementException("order $key not found")
    }

    fun all(): List<Order> = orders.values.sortedBy { it.id }

    fun totals(customer: String?): Map<String, BigDecimal> {
        val picked = all().filter { customer == null || it.customer == customer }
        val amounts = picked.map { order ->
            if (RwFault.on("K1F008")) {
                throw ArithmeticException("K1F008: amount overflow")
            }
            order.amount
        }
        return mapOf("count" to BigDecimal(amounts.size), "sum" to amounts.fold(BigDecimal.ZERO, BigDecimal::add))
    }
}
