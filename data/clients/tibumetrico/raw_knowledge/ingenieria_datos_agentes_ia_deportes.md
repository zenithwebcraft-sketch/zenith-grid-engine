# **Ingeniería de datos, DuckDB y agentes de IA para analítica deportiva en tiempo real: el béisbol como laboratorio de producción**

Construir un sistema de analítica deportiva en tiempo real ya no requiere un clúster de Spark, Kafka y una factura mensual de nube de tres cifras. Con el béisbol como caso práctico —un deporte que genera más de 700,000 lanzamientos por temporada regular y una estimación cercana a 1.77 GB en archivos JSON crudos por campaña (calculada sobre 2,430 juegos a 764 KB cada uno)  
1  
—, un desarrollador puede levantar un pipeline completo de grado ingenieril combinando APIs públicas, validación estricta en **Python** con **Pydantic v2**, almacenamiento analítico local con **DuckDB**, una capa de IA determinista y entrega *push* automatizada vía **Telegram Bot API**. Bajo una heurística ilustrativa de \~4 bytes por token, este diseño reduce el consumo de tokens de los modelos de lenguaje en un 99.80% (489 veces menos tokens por partido) frente a la práctica ingenua de inyectar respuestas JSON crudas en un *prompt*  
2  
.  
El objetivo de esta guía es desmontar la arquitectura pieza por pieza con rigor de producción, pero sin humo corporativo. Cada componente se analiza desde sus compromisos reales: por qué la API gratuita de MLB sirve para aprender y prototipar pero no para lanzar una app comercial  
3  
, por qué DuckDB supera ampliamente a SQLite en agregaciones pero se bloquea si intentas escribir desde varios procesos a la vez  
4  
, y por qué la regla de oro de los agentes de IA en datos es brutalmente simple: **el LLM no hace aritmética**.

## **1\. Arquitectura moderna de un pipeline deportivo ligero y de bajo costo**

Un pipeline de analítica deportiva bien diseñado sigue una topología lineal y fácil de depurar en cinco etapas: extracción desde fuentes HTTP con caché y reintentos, validación de esquema en memoria, persistencia columnar idempotente, cómputo determinista mediante SQL y capa de narración/entrega hacia el usuario final. Todo el núcleo analítico cabe en una sola máquina, un contenedor pequeño o un flujo efímero sin servidores pesados que mantener  
6  
.

### **Ingesta desde APIs públicas: el objeto GUMBO y Statcast**

El punto de entrada más rico y accesible para el béisbol es la **MLB Stats API** (https\://statsapi.mlb.com), que devuelve datos oficiales en JSON sin requerir clave de autenticación  
3  
. Su alcance legal debe quedar claro desde el primer minuto: el aviso de uso de MLB Advanced Media limita estos *endpoints* a uso **individual, no comercial y sin descargas masivas**, y no ofrece documentación oficial, SLA ni garantía de disponibilidad; si alguna vez escalas a un producto comercial necesitas proveedores licenciados como Sportradar o SportsDataIO  
3  
.  
Para proyectos personales y de aprendizaje, los *endpoints* fundamentales cubren desde el calendario diario hasta cada lanzamiento con velocidad y rotación (*spin rate*)  
3  
:

| Endpoint | Propósito principal | Detalle técnico clave |
| :---- | :---- | :---- |
| /api/v1/schedule | Calendario y estado de juegos por fecha | Devuelve gamePk, marcador, equipos y enlace al *feed* 3 |
| /api/v1/teams y /roster | Equipos, divisiones, estadios y plantillas | Filtrar por sportId=1 (MLB) y rosterType 3 |
| /api/v1/standings | Tabla de posiciones por división | Requiere leagueId=103,104 para devolver AL y NL 3 |
| /api/v1/people/{personId}/stats | Líneas estadísticas de jugador | Usar stats=season\&group=hitting (o pitching) 3 |
| /api/v1/game/{gamePk}/boxscore | Estadísticas acumuladas por equipo y jugador | Carga ligera si no necesitas jugada a jugada 3 |
| /api/v1/game/{gamePk}/linescore | Carreras, hits y errores por entrada | Ideal para tableros compactos en vivo 3 |
| /api/v1.1/game/{gamePk}/feed/live | *Feed* completo GUMBO en tiempo real | Debe llamarse en v1.1; bajo v1 devuelve HTTP 404 3 |

El *feed* en vivo **GUMBO** (*Grand Unified Master Baseball Object*) no envía incrementos parciales, sino una fotografía completa del estado del partido en cada actualización  
10  
. Su JSON se organiza en tres nodos raíz: gameData alberga metadatos como datetime.officialDate, status.detailedState, el diccionario players indexado por "ID" \+ personId y absChallenges (seguimiento de retos al sistema automatizado de bolas y strikes vigente en 2026\)  
3  
; liveData contiene el corazón analítico con plays.allPlays (cada aparición al plato y su arreglo playEvents\[\], donde viven pitchData.startSpeed, pitchData.breaks.spinRate, hitData.launchSpeed y hitData.launchAngle), plays.scoringPlays, boxscore, linescore y decisions  
3  
; y metaData expone el control de *polling*, incluyendo wait (10 segundos) y timeStamp en formato UTC  
3  
.  
Un detalle muy valioso para pruebas y reproducibilidad es el *endpoint* /api/v1.1/game/{gamePk}/feed/live/timestamps, que devuelve cientos de marcas temporales (445 en el Juego 5 de la Serie Mundial 2026\)  
3  
. Al pasar ?timecode=yyyymmdd\_\#\#\#\#\#\# al *feed* en vivo puedes "viajar en el tiempo" y reproducir el estado exacto del partido en la quinta entrada para probar tus alertas sin esperar a un juego real  
3  
. Eso sí, el peso importa: según pruebas publicadas en sportsapis.dev, el JSON del Juego 5 de la Serie Mundial 2026 pesó 764 KB (70 jugadas y 255 lanzamientos) y un partido de Triple-A llegó a 993 KB  
3  
. Como las respuestas traen cabecera max-age=10 en el *feed* en vivo y 20 en el calendario, hacer *polling* más rápido que cada 10 segundos no aporta datos nuevos y solo castiga tu ancho de banda  
3  
.  
Para análisis histórico profundo con métricas Statcast (disponibles desde 2008, con velocidad de salida y ángulo desde 2015), la librería Python pybaseball envuelve las consultas a Baseball Savant  
1  
. Ten en cuenta que Baseball Savant limita cada consulta a 30,000 filas, por lo que pybaseball divide automáticamente rangos mayores a 5 días en múltiples peticiones  
16  
.

### **Limpieza y validación de esquemas con Python y Pydantic v2**

Los JSON deportivos reales son un campo minado de inconsistencias: métricas como AVG, OBP, OPS y ERA llegan como cadenas de texto (por ejemplo, ".305") en lugar de flotantes  
17  
, campos de Statcast aparecen como None en lanzamientos sin contacto (o en violaciones del reloj de lanzamiento)  
18  
, y el anidamiento cambia entre versiones de API  
3  
. A diferencia de un dataclass de Python —que guarda un "10" en un campo declarado como int sin quejarse hasta que falla tu lógica  
19  
—, **Pydantic v2** valida y fuerza tipos usando pydantic-core, un motor escrito en Rust que resulta entre 5 y 50 veces más rápido que Pydantic v1  
20  
.  
Para exprimir su rendimiento cuando procesas cientos de miles de lanzamientos en lote, conviene aplicar cuatro optimizaciones clave  
20  
:

1. **Parséalo en un solo paso con** model\_validate\_json() en vez de json.loads() seguido de model\_validate(), evitando materializar diccionarios intermedios en Python  
2. 20  
3. .  
4. **Reutiliza** TypeAdapter **a nivel de módulo** si validas listas enteras de eventos; instanciarlo dentro de un bucle reconstruye el validador en cada iteración  
5. 20  
6. .  
7. **Usa tipos concretos y uniones discriminadas**: list/dict superan a Sequence/Mapping, y según el *benchmark* oficial citado en guías técnicas, TypedDict es cerca de 2.5 veces más rápido que un BaseModel anidado si no necesitas métodos de instancia en los subobjetos  
8. 20  
9. . Para eventos polimórficos (p. ej., lanzamiento frente a sustitución), usa Field(discriminator=...) con campos Literal  
10. 20  
11. .  
12. **Evita validadores** wrap en la ruta crítica porque obligan a materializar los datos en Python; prefiere validadores before o after puntuales, o modo estricto (strict=True) cuando el esquema ya está limpio  
13. 20  
14. .

A continuación, un contrato mínimo en Python que convierte un evento de lanzamiento del *feed* GUMBO en un registro listo para analítica:

```py
from datetime import datetime
from typing import Optional
from pydantic import BaseModel, ConfigDict, Field, field_validator

class PitchEvent(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    game_pk: int
    play_index: int
    event_index: int
    event_ts_utc: datetime
    pitcher_id: int
    batter_id: int
    pitch_type: Optional[str] = None
    start_speed_mph: Optional[float] = Field(default=None, ge=40.0, le=110.0)
    spin_rate_rpm: Optional[int] = Field(default=None, ge=0, le=4500)
    launch_speed_mph: Optional[float] = Field(default=None, ge=0.0, le=130.0)
    launch_angle_deg: Optional[float] = Field(default=None, ge=-90.0, le=90.0)

    @field_validator("start_speed_mph", "launch_speed_mph", mode="before")
    @classmethod
    def coerce_empty_to_none(cls, value):
        if value in ("", "null", "N/A"):
            return None
        return float(value) if value is not None else None
```

Este modelo actúa como aduana estricta: si un sensor falla y reporta una recta de 185.0 mph, el registro se rechaza en milisegundos antes de contaminar tu promedio de velocidad en la base de datos.

### **Almacenamiento analítico local con DuckDB y SQL**

Una vez validados los registros, puedes persistirlos directamente en un único archivo baseball.duckdb o exportarlos a particiones **Parquet** que DuckDB consulta sin paso previo de ETL  
4  
. No hace falta levantar Docker, ni configurar usuarios ni ajustar postgresql.conf. Además, el dialecto SQL de DuckDB está pensado para analistas: incluye QUALIFY para filtrar funciones de ventana sin subconsultas interminables, PIVOT/UNPIVOT nativos, tipos LIST y STRUCT, e integración de cero copia con Pandas y Apache Arrow  
24  
.

## **2\. DuckDB frente a bases tradicionales: por qué gana en analítica y dónde trazar la línea**

Comparar DuckDB con SQLite o PostgreSQL como si fueran rivales idénticos es un error frecuente; son herramientas diseñadas para cargas de trabajo opuestas  
4  
. **SQLite** y **PostgreSQL** son motores **OLTP** (transaccionales) orientados a filas: brillan cuando buscas o actualizas un registro puntual por llave primaria porque todas las columnas de ese registro viven juntas en disco  
4  
. **DuckDB** es un motor **OLAP** (analítico) embebido y orientado a columnas: guarda juntos todos los valores de una misma columna  
6  
.  
Cuando ejecutas una consulta típica de béisbol —por ejemplo, calcular la velocidad de salida promedio y el porcentaje de batazos fuertes por lanzador sobre los 705,000 lanzamientos estimados de la temporada  
2  
—, DuckDB lee *únicamente* las columnas que mencionaste (pitcher\_id, launch\_speed\_mph), aplica compresión columnar más agresiva y ejecuta operaciones vectorizadas procesando lotes de **2,048 valores simultáneamente** con instrucciones SIMD generadas por el compilador  
6  
. SQLite y PostgreSQL tienen que escanear filas enteras llenas de metadatos que no pediste  
4  
.

| Dimensión | DuckDB | SQLite | PostgreSQL |
| :---- | :---- | :---- | :---- |
| Tipo de carga ideal | OLAP (agregaciones, *scans* anchos, *joins* masivos) 6 | OLTP embebido (estado local, colas, búsquedas puntuales) 4 | OLTP multiusuario en producción (APIs, web, concurrencia) 25 |
| Almacenamiento | Columnar, archivo único o Parquet/Arrow directo 24 | Orientado a filas con índices B-tree 26 | Orientado a filas, servidor cliente-servidor 25 |
| Velocidad en GROUP BY / SUM | Muy alta (10–100x más rápido que SQLite en tablas grandes, según blogs técnicos) 7 | Lenta en *scans* grandes; puede agotar memoria a escala masiva 7 | Buena, pero menor que DuckDB en agregaciones de un solo nodo 7 |
| Escrituras pequeñas frecuentes | Más lenta; optimizado para cargas en lote (COPY, Parquet) 4 | Excelente (reportada 2x–500x más rápida que DuckDB en microescrituras) 4 | Excelente con múltiples escritores concurrentes 25 |
| Concurrencia de procesos | Un escritor o múltiples lectores en solo lectura (archivo nativo) 5 | Múltiples lectores simultáneos y un escritor 4 | Lectura y escritura concurrente real para cientos de usuarios 25 |
| Infraestructura | Cero servidores; librería en proceso 6 | Cero servidores; librería en proceso 4 | Requiere servidor, red y mantenimiento 25 |

No existe un *benchmark* universal válido para todos los esquemas y equipos, pero las comparativas publicadas por blogs de ingeniería y proveedores coinciden en la magnitud de la brecha: sobre una tabla de 10 millones de filas con GROUP BY y SUM, DuckDB suele terminar en **menos de 1 segundo**, frente a **5–15 segundos en PostgreSQL** y **más de 20 segundos en SQLite**  
4  
. En comparación con Pandas, pruebas comunitarias publicadas en Medium reportan entre **3 y 5 veces menos consumo de memoria** en *joins* y filtros, además de capacidad de desbordar a disco (*spill to disk*) cuando los datos superan la RAM  
7  
. En ingesta directa de CSV esas mismas pruebas miden tasas de alrededor de **250 MB/s** en hardware de consumo  
7  
.

### **El límite de concurrencia que debes respetar en producción**

Si vas a llevar DuckDB más allá de un notebook personal, su frontera de procesos es el dato arquitectónico más importante que debes conocer: sobre un archivo .duckdb nativo, **un solo proceso puede abrir la base en modo lectura-escritura**, o bien **múltiples procesos pueden abrirla en modo solo lectura**, pero no ambos simultáneamente  
5  
. Además, la documentación oficial de DuckDB desaconseja ejecutar cargas lectura-escritura sobre almacenamiento en red (NAS o carpetas compartidas), ya que el bloqueo de archivos entre sistemas operativos provoca fallos esporádicos difíciles de diagnosticar  
5  
.  
En la práctica tienes tres patrones limpios para producción. El primero es el **dueño único (*Single Writer*)**: un proceso dedicado es el único que abre el .duckdb para escritura, mientras tus workers de API o bot le envían comandos por una cola acotada o RPC interno  
29  
. El segundo es el **híbrido SQLite/PostgreSQL \+ Parquet \+ DuckDB**: usa SQLite o PostgreSQL para estado transaccional (usuarios suscritos, preferencias de alerta, control de deduplicación), escribe eventos en lotes Parquet inmutables y deja que DuckDB los consulte como capa analítica efímera  
4  
. El tercero es **DuckLake**: si necesitas lectura y escritura concurrente desde múltiples procesos sobre un *lakehouse* basado en DuckDB, **DuckLake 1.1** (lanzado junto con DuckDB 2.0) coordina las transacciones a través de un catálogo central en PostgreSQL  
5  
.

## **3\. Sistemas deterministas con IA: separar la matemática de la narrativa**

El error más caro al conectar un LLM a datos deportivos es tratarlo como una base de datos con voz humana. Los modelos de lenguaje predicen tokens de forma autorregresiva: destacan redactando resúmenes con contexto táctico, pero fallan con frecuencia al contar cuántos lanzamientos superaron las 98 mph dentro de un arreglo JSON de 255 eventos. En un sistema determinista con IA, la arquitectura separa estrictamente ambos mundos: **SQL y Python calculan la verdad numérica exacta; el LLM únicamente redacta y estructura la narrativa a partir de esos hechos precalculados**  
32  
.

### **La economía brutal de preagregar en SQL antes de llamar al LLM**

Para dimensionar el impacto real, tomemos el tamaño verificado del Juego 5 de la Serie Mundial 2026 (764 KB, es decir, 782,336 bytes) y comparémoslo con un resumen SQL preagregado en JSON de 1,600 bytes (\~1.5 KB), usando una heurística ilustrativa de \~4 bytes por token y una tarifa de ejemplo de \$3 por millón de tokens de entrada en una API de LLM de gama media  
2  
:

| Estrategia de entrada al LLM | Tamaño por partido | Tokens estimados por partido | Costo por partido (@ \$3/1M tokens) | Costo temporada (2,430 juegos) |
| :---- | :---- | :---- | :---- | :---- |
| Enviar el JSON feed/live crudo | 782,336 bytes (764 KB) 2 | \~195,584 tokens 2 | \$0.587 2 | \$1,425.81 2 |
| Enviar resumen SQL preagregado | 1,600 bytes (\~1.5 KB) 2 | \~400 tokens 2 | \$0.00120 2 | \$2.92 2 |

La diferencia es un recorte ilustrativo del **99.80% en tokens** y un ahorro estimado de **\$1,422.89 por temporada** para un solo reporte por partido, evitando además enterrar tres cifras clave dentro de casi 200,000 tokens de ruido JSON  
2  
.

### **Capa semántica y controles contra alucinaciones**

Si decides ir un paso más allá y permitir que un agente *genere* consultas SQL sobre tus tablas, evita soltarlo directamente contra el esquema físico crudo  
32  
. Interpón una **capa semántica** (vistas SQL curadas o definiciones fijas de métricas) que declare explícitamente las rutas de JOIN permitidas (evitando multiplicación accidental de filas o *fan-out errors*), centralice métricas canónicas (una sola definición aprobada de hard\_hit\_pct o whiff\_rate) y aplique filtros globales obligatorios (por ejemplo, excluir juegos pospuestos o de pretemporada por defecto)  
11  
. Para garantizar trazabilidad, cada ejecución del agente debe verificar primero la consulta contra un caso con respuesta conocida, registrar en logs la consulta exacta, la versión del modelo y el resultado numérico, y exigir al LLM que cite explícitamente los identificadores de los hechos recibidos  
32  
.

### **Salidas estructuradas con Pydantic y los 5 fallos silenciosos**

Cuando el LLM devuelve su análisis, el modo JSON simple (*JSON mode*) no basta porque solo garantiza sintaxis válida, no el cumplimiento de tu esquema  
35  
. Las **salidas estructuradas** (*Structured Outputs* o *strict tool use*) restringen la decodificación a un JSON Schema derivado de tu modelo Pydantic  
20  
. Aun así, validar la *forma* del JSON no garantiza que su *contenido* sea verdadero; un análisis técnico publicado en *Towards Data Science* (septiembre de 2026\) describe cinco modos de fallo silenciosos que atraviesan un validador de esquema sin levantar excepciones  
37  
:

1. **Alucinación de enum**: el modelo elige un valor permitido por el Enum (p. ej., "critico" en vez de "rutinario"), pero semánticamente incorrecto  
2. 37  
3. .  
4. **Fabricación confiada**: en campos de texto libre obligatorios, inventa una explicación plausible aunque no haya datos suficientes  
5. 37  
6. .  
7. **Contradicción cruzada entre campos**: cada campo es válido por separado, pero son imposibles juntos (p. ej., resultado: "Victoria" con marcador 3-5)  
8. 37  
9. .  
10. **Colapso distribucional**: el modelo se refugia en valores seguros y repetitivos, perdiendo varianza real  
11. 37  
12. .  
13. **Alucinación de arreglos**: si el esquema pide un arreglo de alertas, el modelo fabrica elementos fantasma en lugar de devolver \[\] cuando no ocurrió nada relevante  
14. 37  
15. .

La defensa correcta combina tres capas: **esquemas pequeños y descompuestos** (en vez de un objeto gigante de 40 campos)  
36  
, **verificación previa de** stop\_reason **o** refusal (un rechazo del proveedor puede devolver HTTP 200 sin cumplir tu esquema)  
35  
, y **un validador semántico en Python** que compare los números y entidades citados por el LLM contra el diccionario de hechos calculado por DuckDB mediante ValidationInfo, ejecutando un bucle acotado de reintento con el error exacto si detecta una discrepancia  
34  
.

## **4\. Orquestación y entrega push: GitHub Actions, cron externo y Telegram Bot API**

Un pipeline que solo vive en tu laptop no genera valor ni contenido; necesita orquestación confiable y un canal de entrega *push* que empuje alertas relevantes al bolsillo del usuario.

### **GitHub Actions cron en 2026: verdades incómodas, retrasos y precios**

GitHub Actions es tentador porque permite automatizar scripts Python y guardar artefactos sin administrar servidores. Antes de basar tus alertas "en tiempo real" en su disparador schedule, revisa las restricciones documentadas por GitHub y medidas de forma independiente en 2026  
39  
: el intervalo mínimo permitido es de **5 minutos** (actionlint rechaza expresiones como \*/2 \* \* \* \* antes del *push*)  
39  
; los crones solo corren en la **rama por defecto** y en repositorios públicos se desactivan automáticamente tras **60 días sin actividad**  
39  
; y aunque corren en UTC por defecto, admiten una clave opcional timezone con nombre IANA  
39  
. En cuanto a puntualidad, el programador opera bajo *best-effort*: en una muestra medida por Fastero en 2026, las ejecuciones iniciaron con una **mediana de 4.6 minutos de retraso** (7.9 minutos si se programan al minuto :00, frente a 3.3 minutos en otros minutos), mientras que reportes comunitarios de GitHub en 2026 documentan retrasos de varias horas y ejecuciones directamente descartadas sin rastro en el historial  
39  
.  
En costos (vigentes en 2026), los runners estándar en repositorios **públicos** siguen siendo gratuitos, pero en repositorios **privados** consumen una cuota mensual expresada en dólares que se factura **por trabajo redondeando cada ejecución al minuto entero superior**  
39  
:

| Plan de GitHub (2026) | Crédito mensual incluido | Minutos Linux 2-core (\$0.006/min) | Almacenamiento de artefactos |
| :---- | :---- | :---- | :---- |
| Free | \$12 41 | 2,000 min 41 | 500 MB 41 |
| Pro (personal) | \$18 41 | 3,000 min 41 | 1 GB 41 |
| Team | \$18 41 | 3,000 min 41 | 2 GB 41 |
| Enterprise Cloud | \$300 41 | 50,000 min 41 | 50 GB 41 |

Si corres un script privado de 2 minutos cada 15 minutos, consumes **5,952 minutos al mes (\$35.71)**, superando por \$23.71 el plan gratuito  
39  
. La solución pragmática para alertas deportivas puntuales es dejar workflow\_dispatch habilitado en GitHub Actions (con un bloque concurrency: para evitar solapamientos) y dispararlo desde un programador externo con mayor precisión —como un *cron trigger* de Cloudflare Workers— acompañado de un monitor externo (*heartbeat*) que te avise si una ejecución esperada nunca llegó  
40  
.

### **Alertas y reportes interactivos vía Telegram Bot API**

Telegram es el canal *push* ideal para prototipos y comunidades deportivas porque combina mensajes instantáneos, formato enriquecido, botones interactivos y envío de imágenes o reportes sin la fricción de aprobación de otros canales cerrados. Para que tu bot no muera en la novena entrada del séptimo juego, diseña alrededor de sus límites documentados  
46  
: aproximadamente **1 mensaje por segundo** en un mismo chat privado, **20 mensajes por minuto por grupo**, y cerca de **30 mensajes por segundo** en difusión global gratuita (el modo *paid broadcast* sube hasta 1,000 msg/s a 0.1 Telegram Stars por mensaje adicional, solo si cumples el umbral de 100,000 usuarios activos mensuales y un balance de 100,000 Stars)  
46  
. En tamaños, los mensajes de texto admiten hasta **4,096 caracteres** (conviene dividir textos largos por párrafos), callback\_data en botones en línea tiene un tope de **64 bytes** (guarda solo un ID corto, nunca un JSON completo), y el límite estándar de archivos es de 20 MB para descarga, 50 MB para subida y 10 MB para fotos  
46  
. Además, los *updates* entrantes que tu bot no procese se eliminan a las **24 horas** sin emitir error  
48  
.  
El manejo de errores HTTP de la Bot API separa un script amateur de un bot de producción  
47  
:

* **HTTP** 429 Too Many Requests: evita usar time.sleep() dentro de un manejador de webhook o reintentar en bucle inmediato. Lee exactamente parameters.retry\_after en el JSON de respuesta, pausa la cola de salida durante esos segundos (con *jitter* si hay varios workers) y reencola el trabajo  
* 47  
* .  
* **HTTP** 403 Forbidden: el usuario bloqueó al bot; es permanente. Márcalo como inalcanzable y sácalo de la lista de difusión  
* 48  
* .  
* **HTTP** 409 Conflict: error de topología (dos instancias haciendo *long polling* a la vez, o *polling* activo mientras hay un webhook registrado)  
* 48  
* .  
* **HTTP** 400 Bad Request: error en tu *payload* (texto sin escapar en MarkdownV2/HTML, mensaje demasiado largo o grupo migrado a supergrupo con migrate\_to\_chat\_id). Nunca lo reintentes sin reparar el contenido o el ID  
* 48  
* .

Un truco práctico para tableros en vivo es usar editMessageText sobre un único mensaje anclado en lugar de enviar 40 notificaciones seguidas: mejora la experiencia del fanático y reduce drásticamente el riesgo de chocar con el límite de 20 mensajes por minuto en grupos  
49  
.

## **5\. Retos reales de datos en vivo y buenas prácticas de ingeniería**

Cuando pasas del tutorial al mundo real en plena temporada de MLB, el código "feliz" dura menos de 24 horas. Estos son los problemas de ingeniería que definen si tu sistema sobrevive hasta octubre.

### **Idempotencia y correcciones retroactivas del anotador oficial**

El béisbol **no es una bitácora inmutable de solo inserción**. El Anotador Oficial, Elias Sports Bureau o una revisión posterior pueden cambiar el veredicto de una jugada horas o días después de terminado el partido: un doble pasa a ser sencillo con error de avance, una carrera sucia se reclasifica como carrera limpia cargada al lanzador, o un *putout* cambia de campocorto a primera base  
51  
. Del mismo modo, los datos de Statcast (más de 700,000 lanzamientos al año) se recalculan retroactivamente incluso para temporadas anteriores  
1  
.  
Si tu pipeline hace simples INSERT INTO, acabarás con métricas duplicadas o congeladas en la versión errónea del partido. La práctica correcta es la **idempotencia mediante *upsert***: correr el mismo lote diez veces debe producir exactamente el mismo estado en DuckDB. Evita REPLACE INTO (que borra y reinserta rompiendo llaves foráneas y disparadores)  
53  
y utiliza MERGE INTO (soportado en DuckDB 1.4+ y en tablas DuckLake sin llave primaria) o INSERT ... ON CONFLICT DO UPDATE  
54  
:

```sql
MERGE INTO pitch_events AS target
USING (
    SELECT * FROM read_parquet('staging/pitches_latest.parquet')
    QUALIFY ROW_NUMBER() OVER (
        PARTITION BY game_pk, play_index, event_index
        ORDER BY ingested_at_utc DESC
    ) = 1
) AS src
ON (
    target.game_pk = src.game_pk
    AND target.play_index = src.play_index
    AND target.event_index = src.event_index
)
WHEN MATCHED AND target.payload_hash <> src.payload_hash THEN
    UPDATE SET
        pitch_type = src.pitch_type,
        start_speed_mph = src.start_speed_mph,
        spin_rate_rpm = src.spin_rate_rpm,
        launch_speed_mph = src.launch_speed_mph,
        launch_angle_deg = src.launch_angle_deg,
        payload_hash = src.payload_hash,
        updated_at_utc = src.ingested_at_utc
WHEN NOT MATCHED THEN
    INSERT BY NAME;
```

Observa el detalle defensivo del QUALIFY ROW\_NUMBER() \= 1: en DuckDB, MERGE INTO lanza un error explícito si una misma fila destino coincide con más de una fila en la fuente  
54  
. Deduplicar el lote entrante antes de fusionarlo te ahorra caídas nocturnas.

### **Las siete trampas reales de la MLB Stats API**

Pruebas documentadas sobre respuestas reales de statsapi.mlb.com en noviembre de 2026 revelan comportamientos silenciosos que han tumbado cientos de bots en producción  
11  
:

| Trampa observada | Qué ocurre realmente | Cómo defender tu pipeline |
| :---- | :---- | :---- |
| Día sin partidos | /schedule devuelve dates: \[\]; acceder a \["dates"\]\[0\] lanza IndexError 11 | Aplana con \[g for d in data\["dates"\] for g in d\["games"\]\] 11 |
| limit omitido | /stats trunca silenciosamente a **50 filas** sin avisar que faltan datos 11 | Define un limit superior al esperado y verifica len(splits) 11 |
| gamePk duplicados | En la temporada regular 2026 hubo 2,459 entradas para 2,430 gamePk distintos (pospuestos, suspendidos y cancelados comparten ID y pueden marcarse abstractGameState: Final) 11 | Descarta Postponed y Cancelled, filtra por codedGameState y deduplica por gamePk 11 |
| Sin gameType | La consulta de 2026 crece de 2,459 a 2,990 entradas al mezclar *Spring Training*, exhibiciones, postemporada y Juego de Estrellas 11 | Pasa explícitamente gameType=R para temporada regular 11 |
| standings sin leagueId | Devuelve HTTP 200 OK con "records": \[\] sin error alguno 11 | Incluye siempre leagueId=103,104 y valida que la lista no esté vacía 11 |
| standings?date= | Incluye los resultados **de ese mismo día**, no al amanecer de esa fecha 11 | Para posiciones "antes de iniciar la jornada", solicita la fecha del día anterior 11 |
| sportId=1 histórico | En temporadas antiguas (ej. 1937\) incluye clubes de Ligas Negras junto con AL y NL 11 | Filtra explícitamente league.id en (103, 104\) si buscas solo AL/NL 11 |

### **Zonas horarias y dobles carteleras (*doubleheaders*)**

Un error clásico de analítica deportiva es agrupar partidos nocturnos truncando la marca de tiempo UTC (gameDate). Un juego en la costa oeste que inicia por la noche ocurre ya en la madrugada del día siguiente en UTC  
3  
. La regla de oro es almacenar todos los instantes exactos en **UTC** para ordenar eventos y calcular latencias, pero agrupar y particionar jornadas utilizando siempre officialDate (YYYY-MM-DD, fecha oficial local del encuentro)  
3  
. Del mismo modo, no asumas que dos equipos juegan máximo una vez al día: controla doubleHeader (N, Y, S) y gameNumber (1 o 2) si construyes llaves legibles o resúmenes diarios  
13  
.

### **Resiliencia en APIs, logging estructurado y control de tokens**

Trata cualquier API de terceros como un sistema distribuido hostil que fallará tarde o temprano  
60  
. Separa los errores **transitorios** (TimeoutError, cortes de red, HTTP 5xx, 429) de los **deterministas** (400, 401, 403, 404): reintentar un error de sintaxis o un token inválido solo quema cuota y bloquea tu IP  
60  
. Para errores transitorios, usa la librería tenacity con *backoff* exponencial más *jitter* aleatorio (para evitar el efecto *thundering herd* donde todos tus procesos golpean la API al mismo milisegundo), un límite estricto de intentos y propagación del fallo si se agota el presupuesto  
60  
.  
Acompaña esto con *logging* estructurado en JSON (incluyendo request\_id, game\_pk, attempt y duración), y desacopla los efectos externos: si una transacción en DuckDB hace *rollback* y se reintenta por conflicto, tu código no debe enviar el mismo mensaje de Telegram dos veces  
30  
. Mantén un registro local de alertas ya despachadas indexado por (game\_pk, alert\_type, event\_index) antes de disparar cualquier llamada externa  
29  
.

### **Ruta práctica de 5 pasos para construir tu propio sistema**

Si estás aprendiendo programación o ingeniería de datos y quieres convertir esta arquitectura en un proyecto de portafolio (o en una serie de contenido técnico real), sigue este orden incremental:

1. **Día 1 — Extracción reproducible**: descarga el JSON de un juego pasado usando /api/v1.1/game/{gamePk}/feed/live y guarda una copia local en disco para no depender de internet ni violar límites mientras programas  
2. 3  
3. .  
4. **Día 2 — Aduana Pydantic**: escribe tus modelos BaseModel para juegos y lanzamientos, manejando nulos, porcentajes en texto y validaciones físicas de rango  
5. 17  
6. .  
7. **Día 3 — Motor DuckDB idempotente**: crea tus tablas y escribe tu consulta MERGE INTO probando que ingerir el mismo partido dos veces mantiene intacto el conteo de filas  
8. 54  
9. .  
10. **Día 4 — Capa IA determinista**: arma una consulta SQL que devuelva un resumen compacto de \~1.5 KB (top 5 lanzamientos más veloces, batazos con mayor *Exit Velocity*, puntos de inflexión) y pásalo a un LLM para generar una crónica estructurada y validada contra los números reales  
11. 2  
12. .  
13. **Día 5 — Entrega *push***: conecta un bot de Telegram con manejo de retry\_after en 429 y automatiza la ejecución diaria con GitHub Actions (evitando el minuto :00 para sufrir menos retraso) o un *cron* externo hacia workflow\_dispatch  
14. 39  
15. .

Cuando entiendes por qué cada pieza está ahí —la aduana en Rust de Pydantic, el escaneo columnar de DuckDB, la frontera matemática frente al LLM y la idempotencia ante correcciones oficiales—, dejas de armar *scripts* frágiles y empiezas a diseñar sistemas de datos de verdad.

#### **Works cited**

1. pybaseball \- PyPI, [https\://pypi.org/project/pybaseball/](https://pypi.org/project/pybaseball/)  
2. unknown\_url  
3. MLB Stats API 2026: Free statsapi.mlb.com Endpoints and Live Feed, [https\://sportsapis.dev/mlb-stats-api](https://sportsapis.dev/mlb-stats-api)  
4. DuckDB vs SQLite: Enterprise OLAP and OLTP Architecture, [https\://www\.hakunamatatatech.com/our-resources/blog/sqlite](https://www.hakunamatatatech.com/our-resources/blog/sqlite)  
5. Concurrency \- DuckDB, [https\://duckdb.org/docs/2.0/connect/concurrency](https://duckdb.org/docs/2.0/connect/concurrency)  
6. In-depth: DuckDB vs SQLite \- PostHog, [https\://posthog.com/blog/duckdb-vs-sqlite](https://posthog.com/blog/duckdb-vs-sqlite)  
7. DuckDB Benchmarks: The Future of Embedded Analytics \- Medium, [https\://medium.com/@bhagyarana80/duckdb-benchmarks-the-future-of-embedded-analytics-c3bf46b91de2](https://medium.com/@bhagyarana80/duckdb-benchmarks-the-future-of-embedded-analytics-c3bf46b91de2)  
8. MLB API Basics \- Sportradar API, [https\://developer.sportradar.com/baseball/docs/mlb-ig-api-basics](https://developer.sportradar.com/baseball/docs/mlb-ig-api-basics)  
9. MLB Data API Developer Portal \| SportsDataIO, [https\://sportsdata.io/developers/api-documentation/mlb](https://sportsdata.io/developers/api-documentation/mlb)  
10. MLB GUMBO Data Access \- Devpost, [https\://devpost.com/software/mlb-gumbo-data-access](https://devpost.com/software/mlb-gumbo-data-access)  
11. MLB Stats API (statsapi.mlb.com) in Python \- MLBAnalytic, [https\://mlbanalytic.com/articles/query-the-mlb-stats-api-with-python.html](https://mlbanalytic.com/articles/query-the-mlb-stats-api-with-python.html)  
12. MLB — MLB Stats API \| sdv-py \- sportsdataverse-py, [https\://py.sportsdataverse.org/docs/0.2.0/mlb/reference/mlb\_api](https://py.sportsdataverse.org/docs/0.2.0/mlb/reference/mlb_api)  
13. GUMBO DOCUMENTATION \- AWS, [https\://bdata-research-blog-prod.s3.amazonaws.com/uploads/2019/03/GUMBOPDF3-29.pdf](https://bdata-research-blog-prod.s3.amazonaws.com/uploads/2019/03/GUMBOPDF3-29.pdf)  
14. MLB's incoming challenge system isn't the blanket fix you \| theScore, [https\://www\.thescore.com/mlb/news/3352496/ml-bs-incoming-challenge-system-isnt-the-blanket-fix-you-think-it-is](https://www.thescore.com/mlb/news/3352496/ml-bs-incoming-challenge-system-isnt-the-blanket-fix-you-think-it-is)  
15. Confused about gameday websocket events and how to use their, [https\://www\.reddit.com/r/mlbdata/comments/1d5phtj/confused\_about\_gameday\_websocket\_events\_and\_how/](https://www.reddit.com/r/mlbdata/comments/1d5phtj/confused_about_gameday_websocket_events_and_how/)  
16. pybaseball/docs/statcast.md at master \- GitHub, [https\://github.com/jldbc/pybaseball/blob/master/docs/statcast.md](https://github.com/jldbc/pybaseball/blob/master/docs/statcast.md)  
17. MLB Stats API MCP Server: Scores, Stats and Rosters \| AnythingMCP, [https\://anythingmcp.com/guides/mlb-to-mcp](https://anythingmcp.com/guides/mlb-to-mcp)  
18. Complete statcast pitch data : r/Sabermetrics \- Reddit, [https\://www\.reddit.com/r/Sabermetrics/comments/13w71ei/complete\_statcast\_pitch\_data/](https://www.reddit.com/r/Sabermetrics/comments/13w71ei/complete_statcast_pitch_data/)  
19. How to Use Pydantic for LLMs: Schema, Validation & Prompts, [https\://pydantic.dev/articles/llm-intro](https://pydantic.dev/articles/llm-intro)  
20. Pydantic v2 performance optimization: use the Rust core ... \- 友田 陽大, [https\://tomodahinata.com/en/blog/pydantic-v2-performance-optimization-guide](https://tomodahinata.com/en/blog/pydantic-v2-performance-optimization-guide)  
21. Announcement: Pydantic v2 Pre Release, [https\://pydantic.dev/articles/pydantic-v2-alpha](https://pydantic.dev/articles/pydantic-v2-alpha)  
22. Obtain a 5x speedup for free by upgrading to Pydantic v2, [https\://thedataquarry.com/blog/why-pydantic-v2-matters/](https://thedataquarry.com/blog/why-pydantic-v2-matters/)  
23. 7 Hidden Pydantic V2 Performance Hacks That Cut Validation Time, [https\://medium.techkoalainsights.com/7-hidden-pydantic-v2-performance-hacks-that-cut-validation-time-by-70-64ea1e9ca467](https://medium.techkoalainsights.com/7-hidden-pydantic-v2-performance-hacks-that-cut-validation-time-by-70-64ea1e9ca467)  
24. Frequently Asked Questions \- DuckDB, [https\://duckdb.org/faq.html](https://duckdb.org/faq.html)  
25. DuckDB vs SQLite vs PostgreSQL: Which Database Should You, [https\://builder.ai2sql.io/blog/duckdb-vs-sqlite-vs-postgresql](https://builder.ai2sql.io/blog/duckdb-vs-sqlite-vs-postgresql)  
26. DuckDB vs SQLite: A Complete Database Comparison \- DataCamp, [https\://www\.datacamp.com/blog/duckdb-vs-sqlite-complete-database-comparison](https://www.datacamp.com/blog/duckdb-vs-sqlite-complete-database-comparison)  
27. DuckDB vs SQLite for Analytics: Benchmarks, Tradeoffs, and When, [https\://fastero.com/blog/duckdb-vs-sqlite-for-analytics-2026](https://fastero.com/blog/duckdb-vs-sqlite-for-analytics-2026)  
28. pros and cons of DuckDb compared to SQLite? \- Reddit, [https\://www\.reddit.com/r/sqlite/comments/13np8ik/pros\_and\_cons\_of\_duckdb\_compared\_to\_sqlite/](https://www.reddit.com/r/sqlite/comments/13np8ik/pros_and_cons_of_duckdb_compared_to_sqlite/)  
29. How to Handle DuckDB's Single-Process Write Lock in Multi-Worker, [https\://oneuptime.com/blog/post/2026-09-08-handle-duckdb-single-process-write-lock/view](https://oneuptime.com/blog/post/2026-09-08-handle-duckdb-single-process-write-lock/view)  
30. DuckDB Concurrency Starts at the Process Boundary \- Guepard, [https\://guepard.run/blog/duckdb-concurrency-process-boundary](https://guepard.run/blog/duckdb-concurrency-process-boundary)  
31. Does this help with DuckDB concurrency? My main gripe with, [https\://news.ycombinator.com/item?id=47762437](https://news.ycombinator.com/item?id=47762437)  
32. Prevent AI SQL Hallucinations: Verifiable Text-to-SQL \- Singdata, [https\://www\.singdata.com/trending/prevent-ai-sql-hallucinations/](https://www.singdata.com/trending/prevent-ai-sql-hallucinations/)  
33. How Deterministic Search Reduces AI Hallucinations \- YouTube, [https\://www\.youtube.com/shorts/Ld5BKU4OTMg](https://www.youtube.com/shorts/Ld5BKU4OTMg)  
34. How to Minimize LLM Hallucinations with Pydantic Validators, [https\://pydantic.dev/articles/llm-validation](https://pydantic.dev/articles/llm-validation)  
35. Structured output from LLMs: JSON mode, schemas and what still, [https\://www\.honeyhive.ai/learn/structured-output-llm](https://www.honeyhive.ai/learn/structured-output-llm)  
36. I tested structured output from 288 LLM calls and logged every way, [https\://www\.reddit.com/r/Python/comments/1tagc2g/i\_tested\_structured\_output\_from\_288\_llm\_calls\_and/](https://www.reddit.com/r/Python/comments/1tagc2g/i_tested_structured_output_from_288_llm_calls_and/)  
37. Your JSON Is Valid but Your Data Is Wrong: Five Failure Modes LLM, [https\://towardsdatascience.com/your-json-is-valid-but-your-data-is-wrong-five-failure-modes-llm-structured-outputs-wont-catch/](https://towardsdatascience.com/your-json-is-valid-but-your-data-is-wrong-five-failure-modes-llm-structured-outputs-wont-catch/)  
38. How I Stopped Fighting Hallucinations in LLM Data Extraction, [https\://dev.to/\_\_c1b9e06dc90a7e0a676b/how-i-stopped-fighting-hallucinations-in-llm-data-extraction-3bg5](https://dev.to/__c1b9e06dc90a7e0a676b/how-i-stopped-fighting-hallucinations-in-llm-data-extraction-3bg5)  
39. GitHub Actions Cron: 1,406 Scheduled Runs Timed for Delays (2026), [https\://fastero.com/blog/github-actions-cron](https://fastero.com/blog/github-actions-cron)  
40. Scheduled (cron) workflow runs dropped and delayed by hours, [https\://github.com/orgs/community/discussions/207346](https://github.com/orgs/community/discussions/207346)  
41. GitHub Actions Pricing 2026: Rates, Free Tier \| CxM Blog, [https\://blog.cloudexmachina.io/github-actions-pricing](https://blog.cloudexmachina.io/github-actions-pricing)  
42. GitHub Actions Pricing 2026: Free Tier, Per-Minute Rates, Real Costs, [https\://cicdcalculator.com/github-actions](https://cicdcalculator.com/github-actions)  
43. GitHub Actions cron running late? How to start workflows on time, [https\://cronengine.com/guides/github-actions-schedule](https://cronengine.com/guides/github-actions-schedule)  
44. GitHub Actions Scheduled Workflow Not Running or Delayed? (2026), [https\://www\.pingcron.io/blog/github-actions-scheduled-workflow-not-running](https://www.pingcron.io/blog/github-actions-scheduled-workflow-not-running)  
45. Scheduled GitHub Actions workflow runs only sporadically despite a, [https\://github.com/orgs/community/discussions/214082](https://github.com/orgs/community/discussions/214082)  
46. Telegram API guide 2026: features, limits and setup \- SleekFlow, [https\://sleekflow.io/blog/telegram-api](https://sleekflow.io/blog/telegram-api)  
47. Telegram Bot API 429: Handle retry\_after in Your Send Queue, [https\://www\.unifyport.ai/blog/telegram-bot-api-429-retry-after-send-queue/](https://www.unifyport.ai/blog/telegram-bot-api-429-retry-after-send-queue/)  
48. Telegram Bot API: Rate Limits, File Sizes, Errors \- Activepieces, [https\://www\.activepieces.com/blog/telegram-bot-api-rate-limits-file-sizes-errors](https://www.activepieces.com/blog/telegram-bot-api-rate-limits-file-sizes-errors)  
49. Telegram Bot API Limits: Rate Limits, File Sizes and Messages, [https\://innovialabs.uz/en/blog/telegram-bot-api-limits](https://innovialabs.uz/en/blog/telegram-bot-api-limits)  
50. How to solve rate limit errors from Telegram Bot API with GramIO, [https\://gramio.dev/rate-limits](https://gramio.dev/rate-limits)  
51. Scoring Changes \- MLB.com, [https\://www\.mlb.com/official-information/scoring-changes](https://www.mlb.com/official-information/scoring-changes)  
52. What if the score changed after the game? : r/BaseballScorecards, [https\://www\.reddit.com/r/BaseballScorecards/comments/105usmw/what\_if\_the\_score\_changed\_after\_the\_game/](https://www.reddit.com/r/BaseballScorecards/comments/105usmw/what_if_the_score_changed_after_the_game/)  
53. Upsert in SQL: INSERT ON DUPLICATE KEY vs ON CONFLICT, [https\://www\.bytebase.com/blog/sql-upsert/](https://www.bytebase.com/blog/sql-upsert/)  
54. MERGE INTO Statement \- DuckDB, [https\://duckdb.org/docs/2.0/sql/statements/merge\_into](https://duckdb.org/docs/2.0/sql/statements/merge_into)  
55. Upserting \- DuckLake, [https\://ducklake.select/docs/stable/duckdb/usage/upserting](https://ducklake.select/docs/stable/duckdb/usage/upserting)  
56. INSERT Statement \- DuckDB, [https\://duckdb.org/docs/1.4/sql/statements/insert](https://duckdb.org/docs/1.4/sql/statements/insert)  
57. Function: schedule · toddrob99/MLB-StatsAPI Wiki \- GitHub, [https\://github.com/toddrob99/MLB-StatsAPI/wiki/Function:-schedule](https://github.com/toddrob99/MLB-StatsAPI/wiki/Function:-schedule)  
58. Get MLB Game Info by Date and Level — mlb\_game\_pks \- Bill Petti, [https\://billpetti.github.io/baseballr/reference/mlb\_game\_pks.html](https://billpetti.github.io/baseballr/reference/mlb_game_pks.html)  
59. Acquire game context metrics for Major and Minor League games, [https\://billpetti.github.io/baseballr/reference/mlb\_game\_context\_metrics.html](https://billpetti.github.io/baseballr/reference/mlb_game_context_metrics.html)  
60. Retry pattern: Implementing Exponential Backoff \- Medium, [https\://medium.com/@shakyaprabeg/retry-pattern-implementing-exponential-backoff-8ce38387f443](https://medium.com/@shakyaprabeg/retry-pattern-implementing-exponential-backoff-8ce38387f443)  
61. 429 Too Many Requests: what it means and how to fix it \| VMHeaven, [https\://vmheaven.io/blog/troubleshooting/429-too-many-requests](https://vmheaven.io/blog/troubleshooting/429-too-many-requests)  
62. You've Got The Stamina For This Episode \- Python Bytes Podcast, [https\://pythonbytes.fm/episodes/show/350/youve-got-the-stamina-for-this-episode](https://pythonbytes.fm/episodes/show/350/youve-got-the-stamina-for-this-episode)