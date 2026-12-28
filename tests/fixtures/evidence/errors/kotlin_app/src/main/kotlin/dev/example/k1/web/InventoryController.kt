package dev.example.k1.web

import dev.example.k1.RwFault
import dev.example.k1.inventory.InventoryService
import org.springframework.web.bind.annotation.PathVariable
import org.springframework.web.bind.annotation.PostMapping
import org.springframework.web.bind.annotation.RequestBody
import org.springframework.web.bind.annotation.RequestMapping
import org.springframework.web.bind.annotation.RestController

data class QuantityRequest(val quantity: Int)

@RestController
@RequestMapping("/inventory")
class InventoryController(private val inventoryService: InventoryService) {

    @PostMapping("/{sku}/reserve")
    fun reserve(@PathVariable sku: String, @RequestBody req: QuantityRequest): Map<String, Any> =
        mapOf("sku" to sku, "left" to inventoryService.reserve(sku, req.quantity))

    @PostMapping("/{sku}/restock")
    fun restock(@PathVariable sku: String, @RequestBody req: QuantityRequest): Map<String, Any> {
        if (RwFault.on("K1F012")) {
            throw IllegalArgumentException("K1F012: restock quantity rejected")
        }
        val now = inventoryService.restock(sku, req.quantity)
        return mapOf("sku" to sku, "onHand" to now)
    }
}
