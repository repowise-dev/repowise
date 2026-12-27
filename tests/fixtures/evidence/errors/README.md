# Production error fixtures (real captures)

Real events from real apps on Modal, reported by the real Sentry SDKs to a Sentry-compatible capture endpoint and
by OpenTelemetry SDKs/agents to an `otelcol-contrib` collector `file` exporter. Faults are planted in one commit per
app (inert unless the workload names them) so the raising function is known exactly. Sentry events are run
through Relay's store normaliser (`sentry-relay` 0.10.4), the shape the event page's JSON link serves.
`*_latest_*.json` and `sample` objects in `issues_export_*.json` are the `GET .../issues/{id}/events/latest/`
shape, transcribed from Sentry's `IssueEventSerializer` at getsentry/sentry 5c8bc55019 (group ids and
fingerprints there are assigned by this corpus, not by a Sentry server).

Trimmed and scrubbed: frame `vars`, breadcrumbs, modules, extra, user, request headers (except Content-Type),
cookies, env, query strings and request bodies are removed; hosts read `localhost`; OTLP client/peer addresses,
user agents, process command lines and host names are removed. Everything else is as captured.

`ground_truth.json` has one row per file and fault. `raised_in` is the planted (or, for `B` faults, the demo's
own) raising function, repo-relative at the fault commit (null when the stack has no in-app frame); `route` is
the framework's route template. `n5_bundle/` holds the minified bundle and its map for the mapped twin.

| File | App | Fault commit | Fault | Case | Expected raised_in | Route |
|---|---|---|---|---|---|---|
| sentry/event_python_flask.json | fedora-infra/anitya (Flask) | 941548f964 | R6F001 | positive | anitya/admin.py::is_admin | GET / |
| sentry/event_python_flask_stdlib_leaf.json | fedora-infra/anitya (Flask) | 941548f964 | R6F002 | positive | anitya/api.py::api_distro_names | GET /api/distro/names |
| sentry/event_python_fastapi_chained.json | BeterXie/ai_price_radar (FastAPI) | 0c55d53b28 | R1F003 | positive | apps/api/app/routers/public.py::_snapshot_or_404 | GET /api/v1/products |
| sentry/event_python_django.json | getsentry/demo-movie-search backend/django | 59791a7ee9 | SDJANGOF001 | positive | backend/django/movie_search/project/urls.py::trigger_error | GET /sentry-debug/ |
| sentry/event_python_django_demo_error.json | getsentry/demo-movie-search backend/django | 59791a7ee9 | SDJANGOB01 | positive | backend/django/movie_search/show/views.py::index | GET /show/ |
| sentry/event_python_flask_handled.json | sentry-demos/empower flask/ | 9b73ed2c87 | SFLASKB03 | positive | flask/src/main.py::handled_exception | GET /handled |
| sentry/event_python_flask_chained_demo.json | sentry-demos/empower flask/ | 9b73ed2c87 | SFLASKB01 | positive | flask/src/main.py::checkout | POST /checkout |
| sentry/event_go.json | golang-gin-realworld-example-app (gin) | a7457220cc | G1F003 | positive | articles/models.go::articles.FindManyArticle | GET /api/articles |
| sentry/event_go_string_panic.json | golang-gin-realworld-example-app (gin) | a7457220cc | G1F011 | positive | users/models.go::users.UserModel.isFollowing | GET /api/profiles/:username |
| sentry/event_java_chained.json | spring-petclinic (Spring MVC) | 76c688fb24 | J1F012 | positive | src/main/java/org/springframework/samples/petclinic/vet/VetController.java::org.springframework.samples.petclinic.vet.VetController.showResourcesVetList | GET /vets |
| sentry/event_java_jdk_leaf.json | spring-petclinic (Spring MVC) | 76c688fb24 | J1F002 | positive | src/main/java/org/springframework/samples/petclinic/owner/Owner.java::org.springframework.samples.petclinic.owner.Owner.getPet | GET /owners/{ownerId}/pets/{petId}/visits/new |
| sentry/event_node_chained.json | sentry-demos/empower express/ | 2aa383ee48 | SEXPRESSF003 | positive | express/server.js::fetchProducts | GET /products |
| sentry/event_node_anonymous_handler.json | sentry-demos/empower express/ | 2aa383ee48 | SEXPRESSF005 | positive | express/server.js::<anonymous> (app.post /checkout handler) | POST /checkout |
| sentry/event_latest_python.json | fedora-infra/anitya (Flask) | 941548f964 | R6F001 | positive | anitya/admin.py::is_admin | GET / |
| sentry/event_latest_go.json | golang-gin-realworld-example-app (gin) | a7457220cc | G1F001 | positive | articles/models.go::articles.FindOneArticle | GET /api/articles/:slug |
| sentry/event_latest_java.json | spring-petclinic (Spring MVC) | 76c688fb24 | J1F001 | positive | src/main/java/org/springframework/samples/petclinic/owner/OwnerController.java::org.springframework.samples.petclinic.owner.OwnerController.showOwner | GET /owners/{ownerId} |
| sentry/event_latest_node.json | sentry-demos/empower express/ | 2aa383ee48 | SEXPRESSF007 | positive | express/db.js::getProducts | GET /products |
| sentry/events_array.json | fedora-infra/anitya (Flask) | 941548f964 | R6F004 | positive | anitya/api.py::api_get_project_distro | GET /api/project/<distro>/<path:package_name> |
| sentry/events_array.json | fedora-infra/anitya (Flask) | 941548f964 | R6F005 | positive | anitya/api.py::api_get_project_ecosystem | GET /api/by_ecosystem/<ecosystem>/<project_name> |
| sentry/events_array.json | fedora-infra/anitya (Flask) | 941548f964 | R6F006 | positive | anitya/api.py::api_projects | GET /api/projects |
| sentry/events.jsonl | BeterXie/ai_price_radar (FastAPI) | 0c55d53b28 | R1F001 | positive | apps/api/app/database.py::get_db | GET /api/v1/snapshot |
| sentry/events.jsonl | BeterXie/ai_price_radar (FastAPI) | 0c55d53b28 | R1F002 | positive | apps/api/app/routers/public.py::_offer_filters | GET /api/v1/products |
| sentry/events.jsonl | BeterXie/ai_price_radar (FastAPI) | 0c55d53b28 | R1F004 | positive | apps/api/app/routers/public.py::catalog_activity | GET /api/v1/catalog/activity |
| sentry/issues_export_fastapi.json | BeterXie/ai_price_radar (FastAPI) | 0c55d53b28 | R1F001 | positive | apps/api/app/database.py::get_db | GET /api/v1/snapshot |
| sentry/issues_export_fastapi.json | BeterXie/ai_price_radar (FastAPI) | 0c55d53b28 | R1F002 | positive | apps/api/app/routers/public.py::_offer_filters | GET /api/v1/products |
| sentry/issues_export_fastapi.json | BeterXie/ai_price_radar (FastAPI) | 0c55d53b28 | R1F003 | positive | apps/api/app/routers/public.py::_snapshot_or_404 | GET /api/v1/products |
| sentry/issues_export_fastapi.json | BeterXie/ai_price_radar (FastAPI) | 0c55d53b28 | R1F005 | positive | apps/api/app/routers/public.py::meta | GET /api/v1/meta |
| sentry/issues_export_express.json | sentry-demos/empower express/ | 2aa383ee48 | SEXPRESSB02 | positive | -::- | GET /products |
| sentry/issues_export_express.json | sentry-demos/empower express/ | 2aa383ee48 | SEXPRESSF001 | positive | express/server.js::sentryEventContext | GET /success |
| sentry/issues_export_express.json | sentry-demos/empower express/ | 2aa383ee48 | SEXPRESSF007 | positive | express/db.js::getProducts | GET /products |
| otlp/traces_python_flask.json | fedora-infra/anitya (Flask) | 941548f964 | R6F001 | positive | anitya/admin.py::is_admin | GET / |
| otlp/traces_python_flask.json | fedora-infra/anitya (Flask) | 941548f964 | R6F003 | positive | anitya/api.py::api_get_project | GET /api/project/<int:project_id> |
| otlp/traces_python_fastapi.json | BeterXie/ai_price_radar (FastAPI) | 0c55d53b28 | R1F002 | positive | apps/api/app/routers/public.py::_offer_filters | GET /api/v1/products |
| otlp/traces_python_fastapi.json | BeterXie/ai_price_radar (FastAPI) | 0c55d53b28 | R1F004 | positive | apps/api/app/routers/public.py::catalog_activity | GET /api/v1/catalog/activity |
| otlp/traces_python_django.json | getsentry/demo-movie-search backend/django | 59791a7ee9 | SDJANGOF001 | positive | backend/django/movie_search/project/urls.py::trigger_error | GET /sentry-debug/ |
| otlp/traces_go.json | golang-gin-realworld-example-app (gin) | a7457220cc | G1F001 | positive | articles/models.go::articles.FindOneArticle | GET /api/articles/:slug |
| otlp/traces_go.json | golang-gin-realworld-example-app (gin) | a7457220cc | G1F004 | positive | users/models.go::users.UserModel.GetFollowings | GET /api/articles/feed |
| otlp/traces_java.json | spring-petclinic (Spring MVC) | 76c688fb24 | J1F001 | positive | src/main/java/org/springframework/samples/petclinic/owner/OwnerController.java::org.springframework.samples.petclinic.owner.OwnerController.showOwner | GET /owners/{ownerId} |
| otlp/traces_java.json | spring-petclinic (Spring MVC) | 76c688fb24 | J1F012 | positive | src/main/java/org/springframework/samples/petclinic/vet/VetController.java::org.springframework.samples.petclinic.vet.VetController.showResourcesVetList | GET /vets |
| otlp/traces_node.json | sentry-demos/empower express/ | 2aa383ee48 | SEXPRESSF001 | positive | express/server.js::sentryEventContext | GET /success |
| otlp/traces_node.json | sentry-demos/empower express/ | 2aa383ee48 | SEXPRESSF007 | positive | express/db.js::getProducts | GET /products |
| otlp/logs_java.json | spring-petclinic (Spring MVC) | 76c688fb24 | J1F001 | positive | src/main/java/org/springframework/samples/petclinic/owner/OwnerController.java::org.springframework.samples.petclinic.owner.OwnerController.showOwner | GET /owners/{ownerId} |
| otlp/logs_java.json | spring-petclinic (Spring MVC) | 76c688fb24 | J1F012 | positive | src/main/java/org/springframework/samples/petclinic/vet/VetController.java::org.springframework.samples.petclinic.vet.VetController.showResourcesVetList | GET /vets |
| otlp/logs_python_django.json | getsentry/demo-movie-search backend/django | 59791a7ee9 | SDJANGOF002 | positive | backend/django/movie_search/project/views.py::root | GET / |
| otlp/logs_python_django.json | getsentry/demo-movie-search backend/django | 59791a7ee9 | SDJANGOF003 | positive | backend/django/movie_search/project/views.py::server_side | GET /server_side/app/ |
| negative/n1_release_unset.json | fedora-infra/anitya (Flask) | 941548f964 | R6F001 | N1_release_unset | anitya/admin.py::is_admin | GET / |
| negative/n1_release_unset_otlp_traces.json | fedora-infra/anitya (Flask) | 941548f964 | R6F001 | N1_release_unset | anitya/admin.py::is_admin | GET / |
| negative/n2_wrong_release.json | fedora-infra/anitya (Flask) | 941548f964 | R6F001 | N2_wrong_release | anitya/admin.py::is_admin | GET / |
| negative/n2_stale_build_release_java.json | spring-petclinic (Spring MVC) | 76c688fb24 | J1F001 | N2_stale_build_release | src/main/java/org/springframework/samples/petclinic/owner/OwnerController.java::org.springframework.samples.petclinic.owner.OwnerController.showOwner | GET /owners/{ownerId} |
| negative/n3_unreadable_sha.json | BeterXie/ai_price_radar (FastAPI) | 0c55d53b28 | R1F001 | N3_unreadable_sha | apps/api/app/database.py::get_db | GET /api/v1/snapshot |
| negative/n3_non_sha_release.json | BeterXie/ai_price_radar (FastAPI) | 0c55d53b28 | R1F001 | N3_non_sha_release | apps/api/app/database.py::get_db | GET /api/v1/snapshot |
| negative/n4_installed_copy.json | fedora-infra/anitya (Flask) | 941548f964 | R6F001 | N4_installed_copy | anitya/admin.py::is_admin | GET / |
| negative/n5_minified_no_map.json | sentry-demos/empower express/ | 2aa383ee48 | SEXPRESSF001 | N5_minified_no_map | express/server.js::sentryEventContext | GET /success |
| negative/n5_minified_with_map.json | sentry-demos/empower express/ | 2aa383ee48 | SEXPRESSF001 | positive_minified_with_map | express/server.js::sentryEventContext | GET /success |
| negative/n6_shared_route_flask.json | sentry-demos/empower flask/ | 9b73ed2c87 | SFLASKB01 | positive | flask/src/main.py::checkout | POST /checkout |
| negative/n6_shared_route_express.json | sentry-demos/empower express/ | 2aa383ee48 | SEXPRESSB01 | positive | express/server.js::<anonymous> (app.post /checkout handler) | POST /checkout |
| sentry/events_native.jsonl | native_app (sentry-native 0.x, crashpad, C++17/C, -O2 -g) | f7a053b5d8 | NATIVEF1 | positive | src/faults.cpp::crash_null | - |
| sentry/events_native.jsonl | native_app (sentry-native 0.x, crashpad, C++17/C, -O2 -g) | f7a053b5d8 | NATIVEF2 | positive | src/faults.cpp::check_invariant | - |
| sentry/events_native.jsonl | native_app (sentry-native 0.x, crashpad, C++17/C, -O2 -g) | f7a053b5d8 | NATIVEF3 | positive | src/faults.cpp::lookup_index | - |
| sentry/events_native.jsonl | native_app (sentry-native 0.x, crashpad, C++17/C, -O2 -g) | f7a053b5d8 | NATIVEF4 | positive | src/config.cpp::load_config | - |
| sentry/events_native.jsonl | native_app (sentry-native 0.x, crashpad, C++17/C, -O2 -g) | f7a053b5d8 | NATIVEF5 | positive | src/items.cpp::total_weight | - |
| sentry/events_native.jsonl | native_app (sentry-native 0.x, crashpad, C++17/C, -O2 -g) | f7a053b5d8 | NATIVEF6 | positive | src/legacy.c::cmp_records | - |
| sentry/events_native.jsonl | native_app (sentry-native 0.x, crashpad, C++17/C, -O2 -g) | f7a053b5d8 | NATIVEF7 | positive | src/legacy.c::parse_record | - |
| sentry/events_native.jsonl | native_app (sentry-native 0.x, crashpad, C++17/C, -O2 -g) | f7a053b5d8 | NATIVEF8 | positive | src/mathutil.h::checked_ratio | - |
| sentry/events_native.jsonl | native_app (sentry-native 0.x, crashpad, C++17/C, -O2 -g) | f7a053b5d8 | NATIVEF9 | positive | src/items.cpp::Inventory::restock | - |
| sentry/event_native_unsymbolicated.json | native_app (sentry-native 0.x, crashpad, C++17/C, -O2 -g) | f7a053b5d8 | NATIVEF3 | N_unsymbolicated | src/faults.cpp::lookup_index | - |
| sentry/event_native_stripped.json | native_app (sentry-native 0.x, crashpad, C++17/C, -O2 -g) | f7a053b5d8 | NATIVEF1 | N_stripped_binary | src/faults.cpp::crash_null | - |
| sentry/issues_export_native.json | native_app (sentry-native 0.x, crashpad, C++17/C, -O2 -g) | f7a053b5d8 | NATIVEF1 | positive | src/faults.cpp::crash_null | - |
| sentry/issues_export_native.json | native_app (sentry-native 0.x, crashpad, C++17/C, -O2 -g) | f7a053b5d8 | NATIVEF2 | positive | src/faults.cpp::check_invariant | - |
| sentry/issues_export_native.json | native_app (sentry-native 0.x, crashpad, C++17/C, -O2 -g) | f7a053b5d8 | NATIVEF3 | positive | src/faults.cpp::lookup_index | - |
| sentry/issues_export_native.json | native_app (sentry-native 0.x, crashpad, C++17/C, -O2 -g) | f7a053b5d8 | NATIVEF4 | positive | src/config.cpp::load_config | - |
| sentry/issues_export_native.json | native_app (sentry-native 0.x, crashpad, C++17/C, -O2 -g) | f7a053b5d8 | NATIVEF5 | positive | src/items.cpp::total_weight | - |
| sentry/issues_export_native.json | native_app (sentry-native 0.x, crashpad, C++17/C, -O2 -g) | f7a053b5d8 | NATIVEF6 | positive | src/legacy.c::cmp_records | - |
| sentry/issues_export_native.json | native_app (sentry-native 0.x, crashpad, C++17/C, -O2 -g) | f7a053b5d8 | NATIVEF7 | positive | src/legacy.c::parse_record | - |
| sentry/issues_export_native.json | native_app (sentry-native 0.x, crashpad, C++17/C, -O2 -g) | f7a053b5d8 | NATIVEF8 | positive | src/mathutil.h::checked_ratio | - |
| sentry/issues_export_native.json | native_app (sentry-native 0.x, crashpad, C++17/C, -O2 -g) | f7a053b5d8 | NATIVEF9 | positive | src/items.cpp::Inventory::restock | - |
| sentry/issues_export_native.json | native_app (sentry-native 0.x, crashpad, C++17/C, -O2 -g) | f7a053b5d8 | NATIVEF9-STRIPPED | N_stripped_binary | src/items.cpp::Inventory::restock | - |
| sentry/issues_export_native.json | native_app (sentry-native 0.x, crashpad, C++17/C, -O2 -g) | f7a053b5d8 | NATIVEF4-STRIPPED | N_stripped_binary | src/config.cpp::load_config | - |
| sentry/issues_export_native.json | native_app (sentry-native 0.x, crashpad, C++17/C, -O2 -g) | f7a053b5d8 | NATIVEF8-STRIPPED | N_stripped_binary | src/mathutil.h::checked_ratio | - |
| sentry/events_kotlin.jsonl | kotlin_app (Spring Boot 3.5, Kotlin 2.1) | 58259171dc | K1F001 | positive | src/main/kotlin/dev/example/k1/web/OrderController.kt::getOrder | GET /orders/{id} |
| sentry/events_kotlin.jsonl | kotlin_app (Spring Boot 3.5, Kotlin 2.1) | 58259171dc | K1F002 | positive | src/main/kotlin/dev/example/k1/orders/OrderService.kt::findOrder | GET /orders/{id}/status |
| sentry/events_kotlin.jsonl | kotlin_app (Spring Boot 3.5, Kotlin 2.1) | 58259171dc | K1F003 | positive | src/main/kotlin/dev/example/k1/pricing/Pricing.kt::applyDiscount | GET /pricing/quote |
| sentry/events_kotlin.jsonl | kotlin_app (Spring Boot 3.5, Kotlin 2.1) | 58259171dc | K1F004 | positive | src/main/kotlin/dev/example/k1/orders/Formatting.kt::toLine | GET /orders/{id}/line |
| sentry/events_kotlin.jsonl | kotlin_app (Spring Boot 3.5, Kotlin 2.1) | 58259171dc | K1F005 | positive | src/main/kotlin/dev/example/k1/billing/Invoice.kt::parse | POST /invoices/parse |
| sentry/events_kotlin.jsonl | kotlin_app (Spring Boot 3.5, Kotlin 2.1) | 58259171dc | K1F006 | positive | src/main/kotlin/dev/example/k1/catalog/Catalog.kt::lookup | GET /catalog/{sku} |
| sentry/events_kotlin.jsonl | kotlin_app (Spring Boot 3.5, Kotlin 2.1) | 58259171dc | K1F007 | positive | src/main/kotlin/dev/example/k1/shipping/Shipping.kt::rateFor | GET /shipping/rates/{zone} |
| sentry/events_kotlin.jsonl | kotlin_app (Spring Boot 3.5, Kotlin 2.1) | 58259171dc | K1F008 | positive | src/main/kotlin/dev/example/k1/orders/OrderService.kt::totals | GET /orders/totals |
| sentry/events_kotlin.jsonl | kotlin_app (Spring Boot 3.5, Kotlin 2.1) | 58259171dc | K1F009 | positive | src/main/kotlin/dev/example/k1/orders/Order.kt::dueDate | GET /orders/{id}/due |
| sentry/events_kotlin.jsonl | kotlin_app (Spring Boot 3.5, Kotlin 2.1) | 58259171dc | K1F010 | positive | src/main/kotlin/dev/example/k1/pricing/Rules.kt::rateFor | GET /tax/{region} |
| sentry/events_kotlin.jsonl | kotlin_app (Spring Boot 3.5, Kotlin 2.1) | 58259171dc | K1F011 | positive | src/main/kotlin/dev/example/k1/inventory/InventoryService.kt::reserve | POST /inventory/{sku}/reserve |
| sentry/events_kotlin.jsonl | kotlin_app (Spring Boot 3.5, Kotlin 2.1) | 58259171dc | K1F012 | positive | src/main/kotlin/dev/example/k1/web/InventoryController.kt::restock | POST /inventory/{sku}/restock |
| sentry/events_dotnet.jsonl | dotnet_app (ASP.NET Core minimal API, .NET 8) | a346188ac4 | D1F001 | positive | Services/OrderService.cs::GetOrder | GET /orders/{id} |
| sentry/events_dotnet.jsonl | dotnet_app (ASP.NET Core minimal API, .NET 8) | a346188ac4 | D1F002 | positive | Services/PriceMath.cs::ParseDiscount | GET /quotes/{sku} |
| sentry/events_dotnet.jsonl | dotnet_app (ASP.NET Core minimal API, .NET 8) | a346188ac4 | D1F003 | positive | Services/Catalog.cs::Lookup | GET /catalog/{name} |
| sentry/events_dotnet.jsonl | dotnet_app (ASP.NET Core minimal API, .NET 8) | a346188ac4 | D1F004 | positive | Services/InventoryService.cs::CheckStockAsync | GET /stock/{sku} |
| sentry/events_dotnet.jsonl | dotnet_app (ASP.NET Core minimal API, .NET 8) | a346188ac4 | D1F005 | positive | Services/ReportService.cs::Summarize | GET /reports/{region} |
| sentry/events_dotnet.jsonl | dotnet_app (ASP.NET Core minimal API, .NET 8) | a346188ac4 | D1F006 | positive | Services/ShippingService.cs::Quote | GET /shipping/{zone} |
| sentry/events_dotnet.jsonl | dotnet_app (ASP.NET Core minimal API, .NET 8) | a346188ac4 | D1F007 | positive | Services/Ledger.Posting.cs::Post | POST /ledger/{account} |
| sentry/events_dotnet.jsonl | dotnet_app (ASP.NET Core minimal API, .NET 8) | a346188ac4 | D1F008 | positive | Services/TypedCache.cs::Coerce | GET /cache/{key} |
| sentry/events_dotnet.jsonl | dotnet_app (ASP.NET Core minimal API, .NET 8) | a346188ac4 | D1F009 | positive | Text/StringExtensions.cs::ToSlug | POST /slugs |
| sentry/events_dotnet.jsonl | dotnet_app (ASP.NET Core minimal API, .NET 8) | a346188ac4 | D1F010 | positive | none (fail-closed: Models/Money.cs::get_Display) | GET /prices/{amount} |
| sentry/events_dotnet.jsonl | dotnet_app (ASP.NET Core minimal API, .NET 8) | a346188ac4 | D1F011 | positive | none (fail-closed: Program.cs::<Main>$ (inline lambda for GET /status/{component})) | GET /status/{component} |
| sentry/events_dotnet.jsonl | dotnet_app (ASP.NET Core minimal API, .NET 8) | a346188ac4 | D1F012 | positive | Services/OrderService.cs::Cancel | POST /orders/{id}/cancel |
| otlp/traces_kotlin.json | kotlin_app (Spring Boot 3.5, Kotlin 2.1) | 58259171dc | K1F001 | positive | src/main/kotlin/dev/example/k1/web/OrderController.kt::getOrder | GET /orders/{id} |
| otlp/logs_kotlin.json | kotlin_app (Spring Boot 3.5, Kotlin 2.1) | 58259171dc | K1F001 | positive | src/main/kotlin/dev/example/k1/web/OrderController.kt::getOrder | GET /orders/{id} |
| otlp/traces_kotlin.json | kotlin_app (Spring Boot 3.5, Kotlin 2.1) | 58259171dc | K1F002 | positive | src/main/kotlin/dev/example/k1/orders/OrderService.kt::findOrder | GET /orders/{id}/status |
| otlp/logs_kotlin.json | kotlin_app (Spring Boot 3.5, Kotlin 2.1) | 58259171dc | K1F002 | positive | src/main/kotlin/dev/example/k1/orders/OrderService.kt::findOrder | GET /orders/{id}/status |
| otlp/traces_kotlin.json | kotlin_app (Spring Boot 3.5, Kotlin 2.1) | 58259171dc | K1F003 | positive | src/main/kotlin/dev/example/k1/pricing/Pricing.kt::applyDiscount | GET /pricing/quote |
| otlp/logs_kotlin.json | kotlin_app (Spring Boot 3.5, Kotlin 2.1) | 58259171dc | K1F003 | positive | src/main/kotlin/dev/example/k1/pricing/Pricing.kt::applyDiscount | GET /pricing/quote |
| otlp/traces_kotlin.json | kotlin_app (Spring Boot 3.5, Kotlin 2.1) | 58259171dc | K1F004 | positive | src/main/kotlin/dev/example/k1/orders/Formatting.kt::toLine | GET /orders/{id}/line |
| otlp/logs_kotlin.json | kotlin_app (Spring Boot 3.5, Kotlin 2.1) | 58259171dc | K1F004 | positive | src/main/kotlin/dev/example/k1/orders/Formatting.kt::toLine | GET /orders/{id}/line |
| otlp/traces_kotlin.json | kotlin_app (Spring Boot 3.5, Kotlin 2.1) | 58259171dc | K1F005 | positive | src/main/kotlin/dev/example/k1/billing/Invoice.kt::parse | POST /invoices/parse |
| otlp/logs_kotlin.json | kotlin_app (Spring Boot 3.5, Kotlin 2.1) | 58259171dc | K1F005 | positive | src/main/kotlin/dev/example/k1/billing/Invoice.kt::parse | POST /invoices/parse |
| otlp/traces_kotlin.json | kotlin_app (Spring Boot 3.5, Kotlin 2.1) | 58259171dc | K1F006 | positive | src/main/kotlin/dev/example/k1/catalog/Catalog.kt::lookup | GET /catalog/{sku} |
| otlp/logs_kotlin.json | kotlin_app (Spring Boot 3.5, Kotlin 2.1) | 58259171dc | K1F006 | positive | src/main/kotlin/dev/example/k1/catalog/Catalog.kt::lookup | GET /catalog/{sku} |
| otlp/traces_kotlin.json | kotlin_app (Spring Boot 3.5, Kotlin 2.1) | 58259171dc | K1F007 | positive | src/main/kotlin/dev/example/k1/shipping/Shipping.kt::rateFor | GET /shipping/rates/{zone} |
| otlp/logs_kotlin.json | kotlin_app (Spring Boot 3.5, Kotlin 2.1) | 58259171dc | K1F007 | positive | src/main/kotlin/dev/example/k1/shipping/Shipping.kt::rateFor | GET /shipping/rates/{zone} |
| otlp/traces_kotlin.json | kotlin_app (Spring Boot 3.5, Kotlin 2.1) | 58259171dc | K1F008 | positive | src/main/kotlin/dev/example/k1/orders/OrderService.kt::totals | GET /orders/totals |
| otlp/logs_kotlin.json | kotlin_app (Spring Boot 3.5, Kotlin 2.1) | 58259171dc | K1F008 | positive | src/main/kotlin/dev/example/k1/orders/OrderService.kt::totals | GET /orders/totals |
| otlp/traces_kotlin.json | kotlin_app (Spring Boot 3.5, Kotlin 2.1) | 58259171dc | K1F009 | positive | src/main/kotlin/dev/example/k1/orders/Order.kt::dueDate | GET /orders/{id}/due |
| otlp/logs_kotlin.json | kotlin_app (Spring Boot 3.5, Kotlin 2.1) | 58259171dc | K1F009 | positive | src/main/kotlin/dev/example/k1/orders/Order.kt::dueDate | GET /orders/{id}/due |
| otlp/traces_kotlin.json | kotlin_app (Spring Boot 3.5, Kotlin 2.1) | 58259171dc | K1F010 | positive | src/main/kotlin/dev/example/k1/pricing/Rules.kt::rateFor | GET /tax/{region} |
| otlp/logs_kotlin.json | kotlin_app (Spring Boot 3.5, Kotlin 2.1) | 58259171dc | K1F010 | positive | src/main/kotlin/dev/example/k1/pricing/Rules.kt::rateFor | GET /tax/{region} |
| otlp/traces_kotlin.json | kotlin_app (Spring Boot 3.5, Kotlin 2.1) | 58259171dc | K1F011 | positive | src/main/kotlin/dev/example/k1/inventory/InventoryService.kt::reserve | POST /inventory/{sku}/reserve |
| otlp/logs_kotlin.json | kotlin_app (Spring Boot 3.5, Kotlin 2.1) | 58259171dc | K1F011 | positive | src/main/kotlin/dev/example/k1/inventory/InventoryService.kt::reserve | POST /inventory/{sku}/reserve |
| otlp/traces_kotlin.json | kotlin_app (Spring Boot 3.5, Kotlin 2.1) | 58259171dc | K1F012 | positive | src/main/kotlin/dev/example/k1/web/InventoryController.kt::restock | POST /inventory/{sku}/restock |
| otlp/logs_kotlin.json | kotlin_app (Spring Boot 3.5, Kotlin 2.1) | 58259171dc | K1F012 | positive | src/main/kotlin/dev/example/k1/web/InventoryController.kt::restock | POST /inventory/{sku}/restock |
| otlp/traces_dotnet.json | dotnet_app (ASP.NET Core minimal API, .NET 8) | a346188ac4 | D1F001 | positive | Services/OrderService.cs::GetOrder | GET /orders/{id} |
| otlp/logs_dotnet.json | dotnet_app (ASP.NET Core minimal API, .NET 8) | a346188ac4 | D1F001 | positive | Services/OrderService.cs::GetOrder | GET /orders/{id} |
| otlp/traces_dotnet.json | dotnet_app (ASP.NET Core minimal API, .NET 8) | a346188ac4 | D1F002 | positive | Services/PriceMath.cs::ParseDiscount | GET /quotes/{sku} |
| otlp/logs_dotnet.json | dotnet_app (ASP.NET Core minimal API, .NET 8) | a346188ac4 | D1F002 | positive | Services/PriceMath.cs::ParseDiscount | GET /quotes/{sku} |
| otlp/traces_dotnet.json | dotnet_app (ASP.NET Core minimal API, .NET 8) | a346188ac4 | D1F003 | positive | Services/Catalog.cs::Lookup | GET /catalog/{name} |
| otlp/logs_dotnet.json | dotnet_app (ASP.NET Core minimal API, .NET 8) | a346188ac4 | D1F003 | positive | Services/Catalog.cs::Lookup | GET /catalog/{name} |
| otlp/traces_dotnet.json | dotnet_app (ASP.NET Core minimal API, .NET 8) | a346188ac4 | D1F004 | positive | Services/InventoryService.cs::CheckStockAsync | GET /stock/{sku} |
| otlp/logs_dotnet.json | dotnet_app (ASP.NET Core minimal API, .NET 8) | a346188ac4 | D1F004 | positive | Services/InventoryService.cs::CheckStockAsync | GET /stock/{sku} |
| otlp/traces_dotnet.json | dotnet_app (ASP.NET Core minimal API, .NET 8) | a346188ac4 | D1F005 | positive | Services/ReportService.cs::Summarize | GET /reports/{region} |
| otlp/logs_dotnet.json | dotnet_app (ASP.NET Core minimal API, .NET 8) | a346188ac4 | D1F005 | positive | Services/ReportService.cs::Summarize | GET /reports/{region} |
| otlp/traces_dotnet.json | dotnet_app (ASP.NET Core minimal API, .NET 8) | a346188ac4 | D1F006 | positive | Services/ShippingService.cs::Quote | GET /shipping/{zone} |
| otlp/logs_dotnet.json | dotnet_app (ASP.NET Core minimal API, .NET 8) | a346188ac4 | D1F006 | positive | Services/ShippingService.cs::Quote | GET /shipping/{zone} |
| otlp/traces_dotnet.json | dotnet_app (ASP.NET Core minimal API, .NET 8) | a346188ac4 | D1F007 | positive | Services/Ledger.Posting.cs::Post | POST /ledger/{account} |
| otlp/logs_dotnet.json | dotnet_app (ASP.NET Core minimal API, .NET 8) | a346188ac4 | D1F007 | positive | Services/Ledger.Posting.cs::Post | POST /ledger/{account} |
| otlp/traces_dotnet.json | dotnet_app (ASP.NET Core minimal API, .NET 8) | a346188ac4 | D1F008 | positive | Services/TypedCache.cs::Coerce | GET /cache/{key} |
| otlp/logs_dotnet.json | dotnet_app (ASP.NET Core minimal API, .NET 8) | a346188ac4 | D1F008 | positive | Services/TypedCache.cs::Coerce | GET /cache/{key} |
| otlp/traces_dotnet.json | dotnet_app (ASP.NET Core minimal API, .NET 8) | a346188ac4 | D1F009 | positive | Text/StringExtensions.cs::ToSlug | POST /slugs |
| otlp/logs_dotnet.json | dotnet_app (ASP.NET Core minimal API, .NET 8) | a346188ac4 | D1F009 | positive | Text/StringExtensions.cs::ToSlug | POST /slugs |
| otlp/traces_dotnet.json | dotnet_app (ASP.NET Core minimal API, .NET 8) | a346188ac4 | D1F010 | positive | none (fail-closed: Models/Money.cs::get_Display) | GET /prices/{amount} |
| otlp/logs_dotnet.json | dotnet_app (ASP.NET Core minimal API, .NET 8) | a346188ac4 | D1F010 | positive | none (fail-closed: Models/Money.cs::get_Display) | GET /prices/{amount} |
| otlp/traces_dotnet.json | dotnet_app (ASP.NET Core minimal API, .NET 8) | a346188ac4 | D1F011 | positive | none (fail-closed: Program.cs::<Main>$ (inline lambda for GET /status/{component})) | GET /status/{component} |
| otlp/logs_dotnet.json | dotnet_app (ASP.NET Core minimal API, .NET 8) | a346188ac4 | D1F011 | positive | none (fail-closed: Program.cs::<Main>$ (inline lambda for GET /status/{component})) | GET /status/{component} |
| otlp/traces_dotnet.json | dotnet_app (ASP.NET Core minimal API, .NET 8) | a346188ac4 | D1F012 | positive | Services/OrderService.cs::Cancel | POST /orders/{id}/cancel |
| otlp/logs_dotnet.json | dotnet_app (ASP.NET Core minimal API, .NET 8) | a346188ac4 | D1F012 | positive | Services/OrderService.cs::Cancel | POST /orders/{id}/cancel |

Kotlin and C#: `kotlin_app/` (Spring Boot, Kotlin, sentry-spring-boot-starter-jakarta, OpenTelemetry Java agent)
and `dotnet_app/` (ASP.NET Core minimal API, .NET 8, Sentry.AspNetCore, OpenTelemetry .NET) are our own apps at
their fault commits, run on Modal with twelve planted faults each (`RwFault`), the release set to the fault
commit. Pass `--runtime-root /work/repo` for `dotnet_app` (the PDB paths). `sentry/events_{kotlin,dotnet}.jsonl`
hold one SDK event per fault, trimmed to the exception, release, transaction and request method, messages
removed. `otlp/{traces,logs}_{kotlin,dotnet}.json` hold one error span or exception log per fault, the resource
trimmed to service name, version, revision and environment. `index_symbols_{kotlin,dotnet}.json` are the symbols
`repowise init` wrote for each app (test input, not captures). In `ground_truth.json`, `symbol_id` is the
function each fault must name and `frames` every symbol its frames may join, checked against the raw frames.
D1F010 (a property getter) and D1F011 (a handler inline in top-level statements) place nothing by design.

Native (C, C++): `native_app/` is the app's source at its fault commit (our own small app, built on Modal with
sentry-native's crashpad backend at `-O2 -g`, run from `/src/native-app`, so pass `--runtime-root /src/native-app`).
Its events were symbolicated by sentry.io from uploaded debug files, then fetched through the API
(`events_native.jsonl`, one per fault) and through the repowise-sentry plugin (`issues_export_native.json`, org and
project renamed). Trimmed to the exception entry and these tags; threads, debug images, contexts and the user are
removed. `event_native_unsymbolicated.json` was sent before any debug file was uploaded,
`event_native_stripped.json` by a stripped build whose debug files were never uploaded.
