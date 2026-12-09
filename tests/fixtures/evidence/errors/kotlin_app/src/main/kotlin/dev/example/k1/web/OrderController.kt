package dev.example.k1.web

import dev.example.k1.RwFault
import dev.example.k1.orders.OrderService
import dev.example.k1.orders.toLine
import org.springframework.web.bind.annotation.GetMapping
import org.springframework.web.bind.annotation.PathVariable
import org.springframework.web.bind.annotation.RequestMapping
import org.springframework.web.bind.annotation.RequestParam
import org.springframework.web.bind.annotation.RestController

@RestController
@RequestMapping("/orders")
class OrderController(private val orderService: OrderService) {

    @GetMapping("/{id}")
    fun getOrder(@PathVariable id: String): Map<String, Any> {
        if (RwFault.on("K1F001")) {
            throw IllegalStateException("K1F001: order lookup disabled")
        }
        val order = orderService.findOrder(id)
        return mapOf("id" to order.id, "customer" to order.customer, "amount" to order.amount)
    }

    @GetMapping("/{id}/status")
    fun orderStatus(@PathVariable id: String): Map<String, Any> {
        val order = orderService.findOrder(id)
        return mapOf("id" to order.id, "status" to "open")
    }

    @GetMapping("/{id}/line")
    fun orderLine(@PathVariable id: String): String = orderService.findOrder(id).toLine()

    @GetMapping("/{id}/due")
    fun orderDue(@PathVariable id: String): Map<String, Any> {
        val order = orderService.findOrder(id)
        return mapOf("id" to order.id, "due" to order.dueDate().toString())
    }

    @GetMapping("/totals")
    fun totals(@RequestParam(required = false) customer: String?): Map<String, Any> = orderService.totals(customer)
}
