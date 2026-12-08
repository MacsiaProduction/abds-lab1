package lab

import io.ktor.http.*
import io.ktor.serialization.kotlinx.json.*
import io.ktor.server.application.*
import io.ktor.server.plugins.contentnegotiation.*
import io.ktor.server.plugins.statuspages.*
import io.ktor.server.request.*
import io.ktor.server.response.*
import io.ktor.server.routing.*
import kotlinx.serialization.json.*
import java.time.DateTimeException
import java.time.LocalDate
import java.util.concurrent.CancellationException

private class ApiError(
    val status: HttpStatusCode,
    override val message: String,
) : RuntimeException(message)

private fun invalid(
    field: String,
    location: String = "field",
): Nothing = throw ApiError(HttpStatusCode.BadRequest, "invalid \"$field\" $location")

private class EntityNotFound : RuntimeException()

private fun missing(): Nothing = throw EntityNotFound()

private fun date(
    raw: String?,
    field: String,
    location: String = "parameter",
): String {
    if (raw == null || !raw.matches(Regex("[0-9]{4}-[0-9]{2}-[0-9]{2}"))) invalid(field, location)
    try {
        LocalDate.parse(raw)
    } catch (_: DateTimeException) {
        invalid(field, location)
    }
    return raw
}

private fun ApplicationCall.id(): ULong =
    parameters["id"]?.toULongOrNull()
        ?: throw ApiError(HttpStatusCode.BadRequest, "invalid \"id\" parameter")

private fun ApplicationCall.pagination(
    name: String,
    default: ULong,
): ULong {
    val raw = request.queryParameters[name] ?: return default
    if (!raw.matches(Regex("[0-9]+"))) invalid(name, "parameter")
    return raw.toULongOrNull() ?: invalid(name, "parameter")
}

fun Application.module(store: Store) {
    install(ContentNegotiation) { json(lab.json) }
    install(StatusPages) {
        exception<EntityNotFound> { call, _ -> call.respond(HttpStatusCode.NotFound, obj("message" to text("Not found"))) }
        exception<ApiError> { call, error -> call.respond(error.status, obj("message" to text(error.message))) }
        exception<Throwable> { call, error ->
            if (error is CancellationException) throw error
            call.application.environment.log
                .error("Request failed: ${error.javaClass.simpleName}")
            call.respond(HttpStatusCode.InternalServerError, obj("message" to text("Internal server error")))
        }
    }

    suspend fun requireRealty(id: ULong) {
        if (store.realty(id) == null) missing()
    }
    routing {
        get("/ping") { call.respondText("") }
        get("/users/{id}") {
            val row = store.user(call.id()) ?: missing()
            call.respond(row.project("id", "fio", "phone", "phone_prev"))
        }
        get("/realty/{id}") {
            call.respond(
                (store.realty(call.id()) ?: missing()).project("id", "address", "square", "type", "number", "rooms", "floor", "porch"),
            )
        }
        get("/tariffs") {
            val date = date(call.request.queryParameters["date"], "date")
            val row = store.tariff(date) ?: missing()
            call.respond(row.project("id", "name", "price_day_kwph", "price_night_kwph", "valid_from", "valid_to"))
        }
        get("/realty/{id}/readings") {
            val id = call.id()
            val from = date(call.request.queryParameters["date_from"], "date_from")
            val to = date(call.request.queryParameters["date_to"], "date_to")
            if (from > to) invalid("date_from", "parameter")
            requireRealty(id)
            val firstDate = LocalDate.ofEpochDay(0).toString()
            val lastDate = LocalDate.ofEpochDay(65535).toString()
            val rows =
                if (to < firstDate || from > lastDate) {
                    emptyList()
                } else {
                    store
                        .readings(id, maxOf(from, firstDate), minOf(to, lastDate))
                        .map { it.project("reading_date", "user_id", "tariff_id", "gauge_id", "day_kw", "night_kw") }
                }
            call.respond(obj("readings" to JsonArray(rows), "count" to number(rows.size.toLong())))
        }
        get("/realty/{id}/invoices") {
            val id = call.id()
            val limit = call.pagination("limit", 10uL)
            val offset = call.pagination("offset", 0uL)
            requireRealty(id)
            val (rows, count) = store.invoices(id, limit, offset)
            call.respond(
                obj(
                    "invoices" to
                        JsonArray(
                            rows.map { it.project("tariff_id", "gauge_id", "day_kw", "night_kw", "price", "deadline", "created_at") },
                        ),
                    "count" to number(count),
                ),
            )
        }
        get("/realty/{id}/payments") {
            val id = call.id()
            val limit = call.pagination("limit", 10uL)
            val offset = call.pagination("offset", 0uL)
            requireRealty(id)
            val (rows, count) = store.payments(id, limit, offset)
            call.respond(
                obj(
                    "payments" to JsonArray(rows.map { it.project("price", "invoice_deadline", "created_at") }),
                    "count" to number(count),
                ),
            )
        }
    }
}
