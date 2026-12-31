# Bitácora del previsor de precios OMIE

Registro oficial de lo que está aplicado, decidido, descartado y pendiente. Lo leen todas las partes antes de trabajar
y lo actualiza el taller con cada cambio. La comunicación diaria (avisos, informes, propuestas, respuestas de Germán)
va en el documento «Buzón del previsor OMIE»: https://claude.ai/artifact/LRXURj3ufypYv6su68Vm8m

Última actualización: 2026-12-31 (taller).

## 1. Quién trabaja en el previsor y cómo se coordina

| Parte | Cuándo | Qué puede hacer |
| --- | --- | --- |
| Taller (chat principal del previsor) | Cuando Germán lo abre | Investigar, probar y cambiar código con aprobación de Germán. Único sitio donde se modifica el repositorio. |
| Vigilancia diaria (tarea programada) | 22:47 cada día | Solo lectura. Avisa si hay alarmas y lo anota en el Buzón. |
| Revisión semanal (tarea programada) | Lunes 07:18 | Solo lectura. Informe de acierto y pendientes; lo anota en el Buzón. |
| Lanzamiento de respaldo (tarea programada) | 14:10 cada día | Si GitHub no ha arrancado la ejecución del día, la lanza a mano (workflow_dispatch). No cambia nada más. |

Reglas:
1. Antes de empezar, cada parte lee esta bitácora y las entradas recientes del Buzón.
2. Al terminar, cada parte escribe en el Buzón lo que ha visto, propuesto o decidido (con fecha, cifras y quién escribe).
3. Si Germán aprueba un cambio en la vigilancia o en la revisión semanal, se anota en el Buzón como «Aprobado, pendiente
   de aplicar en el taller». Esas partes no tocan el código.
4. El taller aplica los cambios con el procedimiento de siempre y los anota aquí (sección 3) y en el Buzón.

Procedimiento del taller para cambiar código: proponer → probar con el histórico → enseñar resultados → aprobación de
Germán → él hace Fetch origin + Pull origin en GitHub Desktop → se escribe en C:\Users\gport\OneDrive\previsor_precios
(finales de línea CRLF) → se comprueba el archivo en su equipo → él hace Commit + Push → se comprueba en GitHub.
`.github/workflows/previsor.yml` está protegido: lo edita Germán a mano.

Criterios de Germán: rigor, contrastar con la realidad (viento, sol, gas, agua, nuclear, demanda) antes que fiarse de la
estadística; verificar con la fuente antes de entregar; nada de servicios de pago sin avisar; no cambiar nada sin su
aprobación; explicaciones claras ("no me des estos sustos").

## 2. Cómo funciona el sistema (resumen)

- Repositorio público GSDG65/previsor-precios-omie; visor https://gsdg65.github.io/previsor-precios-omie/.
- GitHub Actions dos veces al día (13:45 y 16:35 hora de Madrid; en diciembre GitHub las retrasa hasta 8 h). La
  previsión se congela en la primera ejecución que la emite: datos/previsiones/prevision_AAAA-MM-DD.json (D+1 a D+5).
- Modelo de días análogos (previsor_modelo.py): demanda residual por franjas (madrugada 0–7, subida 7–10, valle solar
  10–15, sostenido 15–19, pico 19–23, cierre 23–24), embalses, estación y tipo de día; precio como proporción del coste
  del ciclo combinado (gas/0,53 + CO2·0,36). Pesa más lo reciente (vida media 365 días).
- Ajustes: sesgo reciente (error del modelo con entradas reales, 14 días), calibración por franja y tramo de viento con
  las previsiones verificadas (datos/verificacion.csv; publicado=1 se excluye), ensanche de la horquilla.
- Meteo: Open-Meteo, 6 modelos; D+1–D+3 best_match × corrección; D+4–D+5 media de modelos × factor anual.
- D+1 se emite normalmente con OMIE ya publicado: los horizontes evaluables son D+2 a D+5.
- Vigilancia automática dentro del previsor: datos/vigilancia.json (previsor_vigilancia.py) con aviso en el visor y
  notificación ntfy.
- Modelos en sombra (no sustituyen al previsor): «sombra» (inercia + lluvia 30 días, datos/previsiones_sombra/) y
  «sombra + solar» (FV 50 % horizontal + 50 % inclinada, datos/previsiones_sombra_solar/). Decidir hacia el 5–10 de
  enero de 2027 si pasan al principal.

## 3. Cambios aplicados (más reciente arriba)

| Fecha | Commit | Cambio | Por qué / resultado de la prueba |
| --- | --- | --- | --- |
| 2026-12-31 | (este) | Si la ejecución arranca entre las 00:00 y las 05:59 se emite como del día anterior (HORA_CORTE_MADRUGADA en actualizacion_diaria.py; log «ejecución de madrugada…») | En fiestas GitHub retrasó ejecuciones hasta pasada la medianoche y se perdió la emisión del 30-dic |
| 2026-12-27 | ff7d81c | Persistencia: D+2–D+5 se acercan un 15 % al último precio publicado (campo "persistencia" del JSON). Demanda de D+2–D+5 corregida con la de REE a D+1 (½ a D+2, ¼ a D+3–D+5; demanda_fuente «modelo ×k (REE D+1)») | Prueba de 18 meses: 13,3 → 12,4 €/MWh juntas (persistencia sola 12,6; demanda sola 13,1); publicadas 17-nov a 28-dic 26,6 → 23,0 con la persistencia. Se cambian con peso_persistencia y peso_demanda_ree |
| 2026-12-26 | a56bf7b | Sesgo de calibración desactivado (se sigue calculando: sesgo_cal_calculado; el ensanche de la horquilla se mantiene). Análogos navideños desactivados | Calibración: prueba de 18 meses 14,0 → 13,3 €/MWh sin ella; publicadas 17-nov a 27-dic 25,4 → 22,7. Navidad: sus días de referencia son de años con gas a 28–35 €/MWh (hoy 63–70) y el 26–27 dic empeoró 13–35 €/MWh. Se reactivan con calibrar_sesgo / navidad_analogos en config_previsor.json |
| 2026-12-24 | 06699eb | Precio de Francia como rasgo de los análogos; Navidad (24-dic a 6-ene) con análogos navideños de años anteriores; sesgo reciente acotado a ±0,15 y anulado si el último precio publicado se aleja más de 0,35×coste de la semana previa | Error D+2–D+5 jul-2025→dic-2026 13,9 → 13,3 €/MWh; D+2 12,0 → 10,7; Navidad 2025-26 15,7 → 13,5. 25-dic-2026: previsión 122 (antes 172–190), real 113. Se desactiva con francia_analogos / navidad_analogos / sesgo_reciente_max / sesgo_reciente_cambio en config_previsor.json |
| 2026-12-23 | f86b081 | Demanda prevista por REE a D+1; Nochebuena y Nochevieja con demanda propia; tope del sesgo de calibración ±0,15 | Propuesto por la vigilancia diaria y aprobado por Germán. Error de demanda D+1 776 → 382 MW; 24-dic modelo 31,2 GW frente a REE 26,8 |
| 2026-12-22 | 748a3f1 | Vigilancia automática (entradas y resultados) con aviso en el visor y notificación | Detectar a tiempo fallos como el del 12–21 dic |
| 2026-12-22 | f496197 | Eólica D+4/D+5 con factor anual (no el de 30 días); vuelta nuclear anunciada no se cuenta hasta verla en la generación real | El factor de 30 días llegó a ×1,4 y el aviso nuclear de ENTSO-E se aplazaba cada día: error D+4 29,6 → 19,6 y D+5 33,2 → 20,4 |
| 2026-12-15 | 61ca494 / 372dcb4 | Visor: tablas desplazables, hora peninsular, resumen 30 días, aviso de datos atrasados, semáforo fijo (barato ≤30, medio 31–150, caro ≥151 €/MWh), detalle técnico plegado, previsión vs realidad 14 días | Revisión del visor pedida por Germán |
| 2026-12-13 | 93882d0 | Modelo en sombra «sombra + solar» | FV D+1 11,5 → 9,7 % de error en retro |
| 2026-12-09 | — | Modelo en sombra «sombra» (inercia + lluvia) | En retro mejoraba al previsor |
| 2026-12-03 | — | Respaldo del precio de España con ENTSO-E si falta OMIE | |
| 2026-11-26 | — | Sesgo por tramo de viento; nuclear con paradas anunciadas; CO2 diario Sendeco2; se guarda NTC (no se usa) | |
| 2026-11-18 | — | Media de varios modelos meteo en D+4/D+5; paso a GitHub Actions | |

## 4. Hallazgos que conviene recordar

- 22-nov a 11-dic: periodo estable (poco viento, Francia cara, precio ≈1,2×coste): error D+2–D+5 16 €/MWh. 18 a 25-dic:
  cambios bruscos de régimen (temporal, Francia barata, más agua, Navidad): 32 €/MWh, aunque la persistencia erraba 71.
- Con entradas perfectas el modelo tiende a quedarse corto (+11 a +20 €/MWh); las sobrestimaciones de finales de
  diciembre venían de los análogos (semanas de calma con Francia cara) y de los sesgos aprendidos de esa racha.
- Francia barata → el previsor se pasa (sesgo −26 €/MWh con Francia < 0,6×coste); Francia cara → se queda corto (+16).
- Estudio de horizontes (jul-2025–dic-2026): con meteo prevista D+2 11,9 / D+5 16,2 / D+7 19,0 €/MWh; D+7 útil, D+8–D+10
  solo como tendencia; cobertura de la horquilla D+7 68 %.
- Valle solar y sostenido son las franjas de más error; en fin de semana y festivos el previsor se queda corto en el
  valle (−23 €/MWh, análisis del 13-dic).
- La curva eólica moderna (2/9,5 m/s) acierta mejor la producción pero no mejora el precio.

- Revisión del 26-dic-2026 (capas): con entradas reales el modelo erraba 12–16 €/MWh en nov-dic; la eólica prevista explicó el empeoramiento del 12 al 23-dic (factor ×1,4); la calibración añadía error encima del sesgo reciente.
- Fallo encontrado el 26-dic-2026: la nuclear prevista (paradas anunciadas, desde el 26-nov) nunca ha entrado en la demanda residual, que usa el último dato real. Sin efecto en diciembre (nuclear real fija en 6,1 GW). Pendiente de corregir cuando haya una parada anunciada con la que probarlo.
- 24–27 dic 2026: con demanda de REE y sin ajustes, el modelo y las variantes en sombra se pasan 25–40 €/MWh (festivos, Francia muy barata, gas bajando, más hidráulica): sin explicar.

- 24–28 dic 2026 (datos de REE en tiempo real): la demanda residual real fue 7–10 GW frente a 10–16 previstos a D+2 o más: demanda del modelo +2–3,6 GW (semana de fiestas), eólica −3 GW el 25–26 y fotovoltaica real 6–7 GW frente a 4,7 previstos (en invierno con sol la producción real supera en un 25–35 % al índice × potencia; es lo que estudia la variante «sombra + solar»).
- El factor anual de la eólica a D+4/D+5 sí ayuda fuera de la época del ×1,4 (error del índice 0,030 → 0,027): se mantiene.

## 5. Descartado (no volver a proponer salvo datos nuevos)

- Curva no lineal / moderna de la eólica para el precio (no mejora el precio).
- Encoger la eólica hacia la climatología (22,2 → 24,8).
- Factor de corrección de la eólica a 30 días en D+4/D+5 (se disparó a ×1,4).
- Horquilla asimétrica; varios puntos por zona solar para nieblas.
- Precios a plazo OMIP (erraban más: 41,1 frente a 20,4; histórico de pago).
- Quitar del todo el sesgo reciente (empeora 13,9 → 15,2).
- Nivel de gas como rasgo de los análogos (13,3 → 13,5).
- Previsión semanal de demanda de ENTSO-E (solo mínimo y máximo diarios; error 1.225 MW frente a 768 del modelo).
- Acercar el precio al de Francia (con o sin capacidad de interconexión): empeora en la prueba de 18 meses.

## 6. Pendientes

- Corregir la nuclear prevista en la demanda residual (actualizacion_diaria.py usa nuc en vez de nuc_d) y probarla con la próxima parada anunciada.
- Vigilar si el exceso de los festivos (24–27 dic) sigue en enero.
- Fotovoltaica en invierno: adelantar la decisión sobre «sombra + solar» (radiación inclinada), que corrige la infravaloración de la FV con sol.
- Evaluar D+1 a ciegas (emisión a media mañana, antes de que OMIE publique). Decide Germán.
- Sesgo por tipo de día (laborable / fin de semana-festivo) en la calibración.
- Bombeo y exportación a Francia en las horas centrales.
- Guardar la indisponibilidad anunciada de ciclos combinados e hidráulica (como la nuclear).
- Hidráulica previa / índice de producible como rasgo.
- Interconexiones (NTC) cuando haya ≥3 semanas de datos.
- Sombra con D+6 a D+10 para medir el horizonte largo.
- Anchura de la horquilla con las curvas agregadas de OMIE.
- Decidir los modelos en sombra hacia el 5–10 de enero de 2027.
- Limpieza en el PC: archivos de paso en evaluacion_horizontes (*_2026122x.*), cache_solar.tgz, carpeta antigua previsor-precios-omie.
