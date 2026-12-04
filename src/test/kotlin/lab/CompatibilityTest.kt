package lab

import io.ktor.client.request.*
import io.ktor.client.statement.*
import io.ktor.http.*
import io.ktor.server.testing.*
import kotlinx.serialization.json.*
import org.assertj.core.api.Assertions.assertThat
import org.junit.jupiter.api.Test

class CompatibilityTest {
    @Test fun `read only routes from the first lab still return their contracts`() =
        testApplication {
            application { module(FakeStore()) }
            assertThat(client.get("/ping").bodyAsText()).isEmpty()
            val paths =
                mapOf(
                    "/users/1" to "phone_prev",
                    "/realty/1" to "address",
                    "/tariffs?date=2025-11-01" to "price_day_kwph",
                    "/realty/1/invoices" to "invoices",
                )
            for ((path, field) in paths) {
                val response = client.get(path)
                assertThat(response.status).describedAs(path).isEqualTo(HttpStatusCode.OK)
                assertThat(json.parseToJsonElement(response.bodyAsText()).jsonObject).containsKey(field)
            }
        }

    @Test fun `readings use both inclusive boundaries and return corrected values`() =
        testApplication {
            val store = FakeStore()

            fun reading(
                date: String,
                createdAt: String,
                day: Long,
            ) = obj(
                "realty_id" to number(1L),
                "user_id" to number(1L),
                "tariff_id" to number(1L),
                "gauge_id" to number(1L),
                "reading_date" to text(date),
                "day_kw" to number(day),
                "night_kw" to number(3L),
                "created_at" to text(createdAt),
            )
            store.readings += reading("2026-10-01", "2026-10-01 12:00:00", 4)
            store.readings += reading("2026-10-01", "2026-10-01 12:00:01", 5)
            store.readings += reading("2026-10-02", "2026-10-02 12:00:00", 10)
            application { module(store) }
            val response = client.get("/realty/1/readings?date_from=2026-10-01&date_to=2026-10-02")
            assertThat(response.status).isEqualTo(HttpStatusCode.OK)
            val payload = json.parseToJsonElement(response.bodyAsText()).jsonObject
            assertThat(payload.id("count")).isEqualTo(2uL)
            val readings = payload.getValue("readings").jsonArray.map { it.jsonObject }
            assertThat(readings.map { it.id("day_kw") }).containsExactly(5uL, 10uL)
            assertThat(readings.first()).doesNotContainKey("created_at")
        }

    @Test fun `payments order pages and count all matching rows`() =
        testApplication {
            val store = FakeStore()
            for (day in 1..3) {
                store.payments +=
                    obj(
                        "realty_id" to number(1L),
                        "price" to number(day.toLong() * 100),
                        "invoice_deadline" to text("2026-11-10"),
                        "created_at" to text("2026-11-0$day 12:00:00"),
                    )
            }
            application { module(store) }

            val queryToExpectedPrices =
                mapOf(
                    "" to listOf(300uL, 200uL, 100uL),
                    "?limit=1&offset=1" to listOf(200uL),
                    "?limit=0" to emptyList(),
                    "?offset=3" to emptyList(),
                )
            for ((query, prices) in queryToExpectedPrices) {
                val response = client.get("/realty/1/payments$query")
                assertThat(response.status).isEqualTo(HttpStatusCode.OK)
                val payload = json.parseToJsonElement(response.bodyAsText()).jsonObject
                assertThat(payload.id("count")).isEqualTo(3uL)
                val payments = payload.getValue("payments").jsonArray.map { it.jsonObject }
                assertThat(payments.map { it.id("price") }).containsExactlyElementsOf(prices)
                assertThat(payments).allSatisfy { entry ->
                    assertThat(entry.keys).containsExactlyInAnyOrder("price", "invoice_deadline", "created_at")
                }
            }
        }

    @Test fun `invalid input and missing entities return JSON messages`() =
        testApplication {
            application { module(FakeStore()) }
            val errors =
                mapOf(
                    "/realty/2/payments" to HttpStatusCode.NotFound,
                    "/realty/1/payments?offset=-1" to HttpStatusCode.BadRequest,
                    "/realty/1/payments?limit=x" to HttpStatusCode.BadRequest,
                    "/realty/2/readings?date_from=2026-10-01&date_to=2026-10-02" to HttpStatusCode.NotFound,
                    "/realty/1/readings?date_from=2026-10-02&date_to=2026-10-01" to HttpStatusCode.BadRequest,
                    "/realty/1/readings?date_from=2026-02-30&date_to=2026-10-01" to HttpStatusCode.BadRequest,
                )
            for ((path, status) in errors) {
                val response = client.get(path)
                assertThat(response.status).describedAs(path).isEqualTo(status)
                assertThat(json.parseToJsonElement(response.bodyAsText()).jsonObject.value("message")).isNotBlank()
            }
        }
}
