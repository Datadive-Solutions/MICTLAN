# Ubicación de las 23 columnas en cada fuente

Analizado el 2026-12-23 con **3 páginas de detalle por fuente**. Las 9 respondieron 200.
Nada se ha escrito en el Excel. Tourmundial queda fuera (verificación anti-bot).

## De dónde leer cada fuente

| Fuente | Origen recomendado |
|---|---|
| Mega Travel | JSON-LD (`script[type="application/ld+json"]`, nodo `Product`), HTML y el bloque `self.__next_f` |
| Consolid | Objeto `"travel"` dentro de `self.__next_f`. Los textos largos vienen como referencia (`"$23"`) a otro bloque |
| Petra | 3 APIs JSON por circuito (`ws.petra.mx/api/…/{cid}`): el HTML de `cto.shtml` llega sin datos |

APIs de Petra: **D** = `CircuitoDetalleCiudadesItinerarios`, **P** = `CircuitoSalidasPrecios`,
**S** = `CircuitoSalidasDias`. Con 10 s entre peticiones, 110 circuitos son unos 55 minutos.

## Mapa

| Columna | Mega Travel | Consolid | Petra |
|---|---|---|---|
| Agencia | config | config | config |
| Código del viaje | JSON-LD `sku` (`MT-30282`) | `travel.code` | `cid` |
| Nombre del viaje | JSON-LD `name` | `travel.title` | D `TituloFix` |
| URL | link de Fase 1 | link de Fase 1 | link de Fase 1 |
| Fecha de consulta | fecha de la corrida | fecha de la corrida | fecha de la corrida |
| Días | `additionalProperty` "Días" | `duration_days` | P `DuracionesList[].Dias` |
| Noches | `additionalProperty` "Noches" | `duration_nights` | P `DuracionesList[].Noches` |
| Países | `additionalProperty` "Países" | `destinations[].country` | D `RegionCountriesCities[].Countries[].Country` |
| Ciudades | `additionalProperty` "Ciudades" | `destinations[].city` | D `CitiesList[].Ciudad` |
| Precio desde | `offers.price` | `base_price` | P `PrecioDesde` (texto "5,400") |
| Moneda | `offers.priceCurrency` | `currency` | P `PrecioDesdeMoneda` |
| Impuestos | texto "+ 999 IMP" junto al precio | **no publicado** | **no publicado** |
| Precio total en MXN | fórmula | fórmula | fórmula |
| Tipo de cambio usado | encabezado "TC 19.99" | **no publicado** | API `GeneralesWeb` → `TC[0].TCambio` |
| Base de ocupación | tabla de tarifas (columna que iguala el precio) | tabla `prices` (HTML), si existe | P `DuracionesList[].Leyenda` |
| Vuelo internacional | "¡Incluye vuelo!" / lista Incluye | listas `includes` / `excludes` | P `PrecioIncluye` (`Incluye`=0 → "Vuelos internacionales") |
| Aerolínea | `additionalProperty` "Aerolíneas" | `airlines` (vacío en las 3) | **no apareció** |
| Hoteles | tabla `.TableHotelsDetail` | `hotel.content` (HTML); null en 1 de 3 | **no apareció** en las APIs |
| Incluye | `.IncludeDetail` | `includes`; null en 1 de 3 | P `PrecioIncluye`, `Incluye`=1 |
| No incluye | bloque "El viaje no incluye" | `excludes`; null en 1 de 3 | P `PrecioIncluye`, `Incluye`=0 |
| Itinerario | `defaultHtml` en `__next_f` (el HTML visible corta en el día 4) | `itinerary` | D `DescripcionPorDia[]` |
| Fechas de salida | `#salidas` (año, mes, días) o días de la semana | `departure_days` (texto: "Viernes", "Diarias" o null) | S `SalidasMesPorDias` o `SalidasDiariasDatos` |
| Vigencia | `offers.priceValidUntil` | `vigencia` | P, mayor `Precios[].FechaTermina` (inferido) |

## Decisiones pendientes

1. **Impuestos no publicados** (Consolid, Petra): se dejan vacíos. La fórmula propuesta los trata como 0
   en el total, así que ese total puede quedar por debajo del real.
2. **Tipo de cambio de Consolid**: sin él, "Precio total en MXN" queda vacío. Opciones: usar el de
   otra fuente, uno fijo en `config.yaml`, o dejarlo vacío.
3. **Fechas de salida sin fecha concreta**: guardar el texto tal cual ("Viernes", "Diarias").
4. **Posibles duplicados (sin confirmar)**: los códigos `CNS-MT-…` de Consolid podrían ser productos
   de Mega Travel.

Los hoteles y aerolíneas de Petra podrían estar en los `.docx` adjuntos (`D.Archivos`); no se descargaron.
