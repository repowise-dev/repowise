package dev.example.k1.web

import dev.example.k1.billing.Invoice
import dev.example.k1.catalog.Catalog
import dev.example.k1.pricing.TaxRules
import dev.example.k1.pricing.applyDiscount
import dev.example.k1.shipping.Shipping
import org.springframework.web.bind.annotation.GetMapping
import org.springframework.web.bind.annotation.PathVariable
import org.springframework.web.bind.annotation.PostMapping
import org.springframework.web.bind.annotation.RequestBody
import org.springframework.web.bind.annotation.RequestParam
import org.springframework.web.bind.annotation.RestController
import java.math.BigDecimal

@RestController
class CommerceController {

    private val taxRules = TaxRules()

    @GetMapping("/pricing/quote")
    fun quote(@RequestParam amount: BigDecimal, @RequestParam code: String): Map<String, Any> =
        mapOf("amount" to amount, "discounted" to applyDiscount(amount, code))

    @PostMapping("/invoices/parse")
    fun parseInvoice(@RequestBody body: Map<String, String>): Map<String, Any> {
        val invoice = Invoice.parse(body["text"] ?: "")
        return mapOf("summary" to invoice.summary())
    }

    @GetMapping("/catalog/{sku}")
    fun item(@PathVariable sku: String): Map<String, Any> {
        val item = Catalog.lookup(sku)
        return mapOf("sku" to item.sku, "name" to item.name, "price" to item.price)
    }

    @GetMapping("/shipping/rates/{zone}")
    fun shippingRate(@PathVariable zone: String): Map<String, Any> =
        mapOf("zone" to zone, "rate" to Shipping.RateTable().rateFor(zone))

    @GetMapping("/tax/{region}")
    fun tax(@PathVariable region: String): Map<String, Any> = mapOf("region" to region, "rate" to taxRules.rateFor(region))
}
