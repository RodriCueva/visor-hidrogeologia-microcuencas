from pathlib import Path
import hashlib
import html
import sqlite3
import unicodedata

import altair as alt
import folium
import geopandas as gpd
import pandas as pd
import streamlit as st
from folium.plugins import Fullscreen
from shapely.geometry import Point
from streamlit_folium import st_folium

st.set_page_config(page_title='Visor hidrogeológico por microcuenca', page_icon='💧', layout='wide', initial_sidebar_state='expanded')

@st.cache_resource
def rutas():
    here = Path(__file__).resolve()
    for folder in (here.parent, *here.parents):
        ins = folder / '01_Insumos' / 'TB_MICROCUENCAS.gpkg'
        e2 = folder / '03_Resultados' / 'ETAPA_2_CARACTERIZACION_SIMPLE'
        if ins.exists() and (e2 / 'BD_HIDROGEOLOGIA_MICROCUENCAS.sqlite').exists():
            return ins, e2
    # Permite también ejecutar desde una carpeta con los tres archivos juntos.
    for folder in (here.parent, *here.parents):
        ins = folder / 'TB_MICROCUENCAS.gpkg'
        if ins.exists() and (folder / 'BD_HIDROGEOLOGIA_MICROCUENCAS.sqlite').exists():
            return ins, folder
    raise FileNotFoundError('No se encontraron los insumos hidrogeológicos. Revisa la estructura de carpetas.')

try:
    MICRO, E2 = rutas()
except Exception as exc:
    st.error(str(exc))
    st.stop()

BD = E2 / 'BD_HIDROGEOLOGIA_MICROCUENCAS.sqlite'
GEOM = E2 / 'HIDROGEOLOGIA_MICROCUENCAS.gpkg'
CAPA = 'HIDROGEOLOGIA_MICROCUENCAS'
for ruta in (MICRO, BD, GEOM):
    if not ruta.exists():
        st.error(f'Archivo no encontrado: {ruta}')
        st.stop()

ALIAS = {'A_Huallaga': 'Alto Huallaga', 'Canete': 'Cañete', 'Chillon': 'Chillón', 'Lurin': 'Lurín', 'Perene': 'Perené', 'Rimac': 'Rímac'}

@st.cache_data(show_spinner='Cargando inventario de microcuencas...')
def inventario(path, mtime):
    import fiona
    frames, capas = [], {}
    for layer in fiona.listlayers(path):
        if not layer.startswith('Microcuencas_'):
            continue
        nombre = layer.replace('Microcuencas_', '')
        nombre = ALIAS.get(nombre, nombre.replace('_', ' '))
        df = gpd.read_file(path, layer=layer, ignore_geometry=True)
        if 'ID_MICRO' not in df:
            continue
        df = df[['ID_MICRO']].copy()
        df['ID_MICRO'] = pd.to_numeric(df['ID_MICRO'], errors='coerce')
        df = df.dropna(subset=['ID_MICRO'])
        df['ID_MICRO'] = df['ID_MICRO'].astype('int64')
        df['UH'] = nombre
        frames.append(df)
        capas[nombre] = layer
    if not frames:
        raise ValueError('No se encontraron capas Microcuencas_ en el GeoPackage.')
    return pd.concat(frames, ignore_index=True), capas

@st.cache_data(show_spinner=False, max_entries=12)
def microcuencas_uh(path, mtime, layer, tolerancia=30):
    g = gpd.read_file(path, layer=layer)[['ID_MICRO', 'geometry']].copy()
    if g.crs is None:
        raise ValueError('La capa de microcuencas no tiene CRS.')
    if g.crs.is_geographic:
        g = g.to_crs(32718)
    g['ID_MICRO'] = pd.to_numeric(g['ID_MICRO'], errors='coerce').astype('Int64')
    g = g.dropna(subset=['ID_MICRO', 'geometry'])
    g.geometry = g.geometry.simplify(tolerancia, preserve_topology=True)
    return g.to_crs(4326)

@st.cache_data(show_spinner=False, max_entries=100)
def microcuenca_detalle(path, mtime, layer, mid):
    import pyogrio
    g = pyogrio.read_dataframe(path, layer=layer, where=f'ID_MICRO = {int(mid)}')
    if g.crs is None:
        raise ValueError('La microcuenca no tiene CRS.')
    return g

@st.cache_data(show_spinner=False, max_entries=100)
def resumen_micro(path, mtime, mid):
    with sqlite3.connect(path) as conn:
        return pd.read_sql_query('''
            SELECT UNI_HIDROGEO, MODELO_TIP, SUBMODELO, MODELO,
                   N_POLIGONOS, N_INTERSECCIONES, AREA_KM2, PORC_MICRO
            FROM TB_RESUMEN_HIDROGEOLOGIA
            WHERE ID_MICRO = ?
            ORDER BY AREA_KM2 DESC
        ''', conn, params=(int(mid),))

@st.cache_data(show_spinner=False, max_entries=100)
def control_micro(path, mtime, mid):
    with sqlite3.connect(path) as conn:
        return pd.read_sql_query('SELECT * FROM TB_CONTROL_HIDROGEOLOGIA WHERE ID_MICRO = ?', conn, params=(int(mid),))

@st.cache_data(show_spinner='Cargando hidrogeología seleccionada...', max_entries=40)
def hidrogeologia_micro(path, mtime, mid):
    import pyogrio
    g = pyogrio.read_dataframe(path, layer=CAPA, where=f'ID_MICRO = {int(mid)}')
    if not g.empty and g.crs is None:
        raise ValueError('La capa hidrogeológica no tiene CRS.')
    return g

# Paleta extendida: una categoría UNI_HIDROGEO conserva su color entre microcuencas.
PALETA = ['#B77843','#568CA5','#A89B56','#C97D70','#658B72','#9076A5',
          '#D4A95C','#7F9BA3','#B58C82','#6980B4','#A4A66B','#8E7D65',
          '#6A9F9D','#BD8BBD','#B6A17D','#7794C0','#C7A37B','#6B8473',
          '#D08E9A','#8F9F5C','#A77D9D','#6DADB0','#C58D57','#7B86A7',
          '#B3A2C6','#779F84','#C0A36B','#7A9C91']
SIN_CLASIFICACION = 'Sin clasificación'
COLOR_SIN_CLASIFICACION = '#9299A1'
COLOR_SIN_COBERTURA = '#E7E9EC'

def clasificacion(valor):
    if pd.isna(valor) or str(valor).strip().lower() in ('', 'nan', 'none', 'null'):
        return SIN_CLASIFICACION
    return str(valor).strip()

@st.cache_data(show_spinner=False)
def categorias_principales(path, mtime):
    with sqlite3.connect(path) as conn:
        df = pd.read_sql_query('SELECT DISTINCT UNI_HIDROGEO FROM TB_RESUMEN_HIDROGEOLOGIA', conn)
    return sorted({clasificacion(v) for v in df['UNI_HIDROGEO'] if clasificacion(v) != SIN_CLASIFICACION})

def construir_colores(categorias):
    # Mapa determinista de categorías: evita que el color dependa de la microcuenca.
    colores = {nombre: PALETA[i % len(PALETA)] for i, nombre in enumerate(categorias)}
    colores[SIN_CLASIFICACION] = COLOR_SIN_CLASIFICACION
    return colores

TILES = {
    'Relieve topográfico (Esri)': ('https://server.arcgisonline.com/ArcGIS/rest/services/World_Topo_Map/MapServer/tile/{z}/{y}/{x}', 'Tiles © Esri'),
    'CartoDB claro': ('CartoDB positron', 'CartoDB'),
    'OpenStreetMap': ('OpenStreetMap', 'OpenStreetMap'),
    'Sin mapa base': (None, None),
}

def crear_mapa(base):
    tiles, attr = TILES[base]
    mapa = folium.Map(location=[-11.3, -76.5], zoom_start=8, tiles=tiles, attr=attr,
                      control_scale=True, prefer_canvas=True)
    Fullscreen(position='topright').add_to(mapa)
    return mapa

st.markdown('''<style>
.block-container{padding-top:1.25rem;padding-bottom:2rem;max-width:1550px}
[data-testid="stMetric"]{border:1px solid rgba(140,150,150,.22);border-radius:12px;padding:12px 15px}
[data-testid="stMetricLabel"]{font-size:.85rem}
[data-testid="stMetricValue"]{font-size:1.65rem}
.legend-row{display:flex;align-items:center;gap:8px;margin:5px 0;font-size:.87rem}
.legend-swatch{width:13px;height:13px;flex:none;border:1px solid #777;border-radius:2px}
</style>''', unsafe_allow_html=True)

st.title('Visor hidrogeológico por microcuenca')
st.caption('Caracterización hidrogeológica · Unidades hidrogeológicas · UNI_HIDROGEO · Análisis de áreas en EPSG:32718')

try:
    micros, capas = inventario(str(MICRO), MICRO.stat().st_mtime)
    categorias = categorias_principales(str(BD), BD.stat().st_mtime)
    COLORES = construir_colores(categorias)
except Exception as exc:
    st.exception(exc)
    st.stop()

uhs = sorted(capas.keys())
if 'hidro_uh_actual' not in st.session_state:
    st.session_state.hidro_uh_actual = 'Huaura' if 'Huaura' in uhs else uhs[0]
if 'hidro_id_actual' not in st.session_state:
    st.session_state.hidro_id_actual = None
if 'hidro_vista_detalle' not in st.session_state:
    st.session_state.hidro_vista_detalle = False

with st.sidebar:
    st.header('Consulta')
    uh = st.selectbox('Unidad hidrográfica', uhs, key='hidro_uh_actual')
    ids = sorted(micros.loc[micros.UH == uh, 'ID_MICRO'].unique().tolist())
    st.caption(f'{len(ids):,} microcuencas disponibles')
    buscar = st.text_input('Buscar ID_MICRO', placeholder='Ej. 200005')
    if st.button('Buscar microcuenca', use_container_width=True):
        try:
            mid_buscado = int(buscar.strip())
            if mid_buscado in ids:
                st.session_state.hidro_id_actual = mid_buscado
                st.session_state.hidro_vista_detalle = True
                st.rerun()
            else:
                st.warning('El ID no pertenece a la unidad hidrográfica seleccionada.')
        except ValueError:
            st.warning('Introduce un identificador numérico.')
    if st.button('Mostrar todas las microcuencas', use_container_width=True):
        st.session_state.hidro_vista_detalle = False
        st.session_state.hidro_id_actual = None
        st.rerun()
    st.divider()
    st.subheader('Cartografía')
    base = st.selectbox('Mapa base', list(TILES), index=0)
    st.caption('Los mapas base requieren internet; los datos hidrogeológicos y las microcuencas se leen de archivos locales.')
    st.divider()
    st.caption('Haz clic sobre una microcuenca en el mapa general o utiliza el buscador.')

if st.session_state.hidro_id_actual not in ids:
    st.session_state.hidro_id_actual = None
    st.session_state.hidro_vista_detalle = False

if not st.session_state.hidro_vista_detalle:
    st.subheader(f'Microcuencas de {uh}')
    st.caption('Haz clic dentro de una microcuenca para abrir su ficha hidrogeológica.')
    try:
        general = microcuencas_uh(str(MICRO), MICRO.stat().st_mtime, capas[uh])
    except Exception as exc:
        st.exception(exc)
        st.stop()
    mapa = crear_mapa(base)
    folium.GeoJson(
        general.to_json(), name='Microcuencas',
        style_function=lambda f: {'fillColor':'#6ea9a0','fillOpacity':0.25,'color':'#4d817c','weight':0.65},
        highlight_function=lambda f: {'fillColor':'#e6b85c','fillOpacity':0.60,'color':'#b67522','weight':2},
        tooltip=folium.GeoJsonTooltip(fields=['ID_MICRO'], aliases=['ID_MICRO:'], sticky=True),
    ).add_to(mapa)
    minx, miny, maxx, maxy = general.total_bounds
    mapa.fit_bounds([[miny, minx], [maxy, maxx]])
    evento = st_folium(mapa, height=660, use_container_width=True,
                       key=f'hidro_general_{uh}_{base}', returned_objects=['last_object_clicked'])
    click = evento.get('last_object_clicked') if evento else None
    if click and 'lat' in click and 'lng' in click:
        punto = Point(click['lng'], click['lat'])
        posibles = general[general.geometry.intersects(punto)]
        if not posibles.empty:
            st.session_state.hidro_id_actual = int(posibles.iloc[0]['ID_MICRO'])
            st.session_state.hidro_vista_detalle = True
            st.rerun()
    st.caption('Los límites del mapa general se simplifican solo para visualización; las geometrías originales permanecen intactas.')
else:
    mid = int(st.session_state.hidro_id_actual)
    try:
        micro = microcuenca_detalle(str(MICRO), MICRO.stat().st_mtime, capas[uh], mid)
        resumen = resumen_micro(str(BD), BD.stat().st_mtime, mid)
        control = control_micro(str(BD), BD.stat().st_mtime, mid)
        hidro = hidrogeologia_micro(str(GEOM), GEOM.stat().st_mtime, mid)
    except Exception as exc:
        st.exception(exc)
        st.stop()
    if micro.empty:
        st.warning('No se encontró la geometría de la microcuenca.')
        st.stop()

    area = float(micro.to_crs(32718).geometry.area.sum() / 1e6)
    cobertura = float(control.iloc[0]['COBERTURA_PCT']) if not control.empty else float(resumen['PORC_MICRO'].sum())
    area_sin_cobertura = max(0.0, float(control.iloc[0]['DIF_AREA_KM2'])) if not control.empty else max(0.0, area * (1 - cobertura / 100))
    st.subheader(f'Microcuenca {mid} · {uh}')
    c1, c2, c3 = st.columns(3)
    c1.metric('Área de microcuenca', f'{area:,.3f} km²')
    c2.metric('Unidades hidrogeológicas', f'{resumen["UNI_HIDROGEO"].map(clasificacion).nunique():,}' if not resumen.empty else '0')
    c3.metric('Cobertura hidrogeológica', f'{cobertura:.2f} %')
    if area_sin_cobertura > 1e-7:
        st.info(f'Sin cobertura espacial hidrogeológica: {area_sin_cobertura:.4f} km² ({max(0, 100 - cobertura):.2f} % de la microcuenca). No se asigna ninguna clase a esta superficie.')
    if cobertura > 100.01:
        st.warning('La cobertura supera el 100 %. Revisa posibles superposiciones.')

    if not resumen.empty:
        resumen = resumen.copy()
        for col in ['UNI_HIDROGEO', 'MODELO_TIP', 'SUBMODELO', 'MODELO']:
            resumen[col] = resumen[col].map(clasificacion)
        resumen['COLOR'] = resumen['UNI_HIDROGEO'].map(COLORES).fillna(COLOR_SIN_CLASIFICACION)
        resumen['PORC_TEXTO'] = resumen['PORC_MICRO'].map(lambda x: f'{x:.2f} %')
        # Agregación por UNI_HIDROGEO para mapa, gráfico y leyenda coherentes.
        distribucion = (resumen.groupby('UNI_HIDROGEO', as_index=False)
                        .agg(AREA_KM2=('AREA_KM2', 'sum'), PORC_MICRO=('PORC_MICRO', 'sum'),
                             N_INTERSECCIONES=('N_INTERSECCIONES', 'sum'))
                        .sort_values('AREA_KM2', ascending=False).reset_index(drop=True))
        distribucion['COLOR'] = distribucion['UNI_HIDROGEO'].map(COLORES).fillna(COLOR_SIN_CLASIFICACION)
        distribucion['PORC_TEXTO'] = distribucion['PORC_MICRO'].map(lambda x: f'{x:.2f} %')
    else:
        distribucion = pd.DataFrame(columns=['UNI_HIDROGEO','AREA_KM2','PORC_MICRO','N_INTERSECCIONES','COLOR','PORC_TEXTO'])

    mapa_col, datos_col = st.columns([1.20, 1.15], gap='medium')
    with mapa_col:
        st.markdown('#### Mapa temático hidrogeológico')
        mapa = crear_mapa(base)
        if not hidro.empty:
            hidro = hidro.to_crs(4326)
            for _, r in hidro.iterrows():
                tipo = clasificacion(r.get('UNI_HIDROGEO'))
                color = COLORES.get(tipo, COLOR_SIN_CLASIFICACION)
                area_h = float(r['AREA_KM2'])
                porc = float(r['PORC_MICRO'])
                tooltip = (f'<b>Unidad hidrogeológica:</b> {html.escape(tipo)}<br>'
                           f'<b>Área:</b> {area_h:.4f} km² · <b>Porcentaje:</b> {porc:.2f}%')
                folium.GeoJson(
                    r.geometry.__geo_interface__,
                    style_function=lambda f, c=color: {'fillColor':c, 'fillOpacity':0.78, 'color':'#4a5358', 'weight':0.7},
                    highlight_function=lambda f: {'weight':2.2, 'color':'#172c43', 'fillOpacity':0.92},
                    tooltip=folium.Tooltip(tooltip, sticky=True, style='font-size:13px;max-width:420px;'),
                    popup=folium.Popup(tooltip, max_width=470),
                ).add_to(mapa)
        limite = micro.to_crs(4326)
        for g in limite.geometry:
            folium.GeoJson(g.__geo_interface__, name='Límite de microcuenca',
                           style_function=lambda f: {'fillOpacity':0, 'color':'#202f39', 'weight':3},
                           interactive=False).add_to(mapa)
        minx, miny, maxx, maxy = limite.total_bounds
        dx, dy = max(maxx-minx, 0.002), max(maxy-miny, 0.002)
        mapa.fit_bounds([[miny-dy*0.14, minx-dx*0.14], [maxy+dy*0.14, maxx+dx*0.14]])
        st_folium(mapa, height=625, use_container_width=True,
                  key=f'hidro_detalle_{mid}_{base}', returned_objects=[])
        st.caption('Pasa el cursor sobre cada polígono para consultar unidad hidrogeológica, área y porcentaje.')

    with datos_col:
        st.markdown('#### Distribución por unidad hidrogeológica')
        if distribucion.empty:
            st.info('No se encontraron clasificaciones hidrogeológicas para esta microcuenca.')
        else:
            limite_x = max(113, float(distribucion['PORC_MICRO'].max()) * 1.20 + 3)
            orden = distribucion['UNI_HIDROGEO'].tolist()
            barras = alt.Chart(distribucion).mark_bar(size=24, cornerRadiusEnd=3).encode(
                x=alt.X('PORC_MICRO:Q', title='Porcentaje de microcuenca (%)', scale=alt.Scale(domain=[0, limite_x])),
                y=alt.Y('UNI_HIDROGEO:N', sort=orden, title=None, axis=alt.Axis(labelLimit=350, labelFontSize=11)),
                color=alt.Color('UNI_HIDROGEO:N', scale=alt.Scale(domain=orden, range=distribucion['COLOR'].tolist()), legend=None),
                tooltip=[alt.Tooltip('UNI_HIDROGEO:N', title='Unidad hidrogeológica'),
                         alt.Tooltip('AREA_KM2:Q', format='.4f', title='Área (km²)'),
                         alt.Tooltip('PORC_MICRO:Q', format='.2f', title='Porcentaje (%)')]
            )
            etiquetas = alt.Chart(distribucion).mark_text(align='left', baseline='middle', dx=7, fontSize=12, fontWeight='bold').encode(
                x=alt.X('PORC_MICRO:Q', scale=alt.Scale(domain=[0, limite_x])),
                y=alt.Y('UNI_HIDROGEO:N', sort=orden), text='PORC_TEXTO:N', color=alt.value('#B7C2CC')
            )
            grafico = (barras + etiquetas).properties(height=max(280, len(distribucion)*52)).configure_view(strokeWidth=0)
            st.altair_chart(grafico, use_container_width=True)
            with st.expander('Leyenda y distribución', expanded=True):
                for _, r in distribucion.iterrows():
                    nombre = html.escape(r['UNI_HIDROGEO'])
                    st.markdown(f'<div class="legend-row"><span class="legend-swatch" style="background:{r["COLOR"]}"></span><span>{nombre} — <b>{r["PORC_MICRO"]:.2f}%</b></span></div>', unsafe_allow_html=True)
                if area_sin_cobertura > 1e-7:
                    st.markdown(f'<div class="legend-row"><span class="legend-swatch" style="background:{COLOR_SIN_COBERTURA}"></span><span>Sin cobertura espacial — <b>{max(0, 100-cobertura):.2f}%</b></span></div>', unsafe_allow_html=True)

    # El detalle descriptivo ocupa todo el ancho, debajo del mapa y del gráfico.
    st.markdown('##### Detalle por unidad hidrogeológica')
    st.caption('Las descripciones de Submodelo y Modelo se muestran completas, sin recortar el texto.')
    if resumen.empty:
        st.info('No hay descripciones hidrogeológicas para esta microcuenca.')
    else:
        tabla = resumen[['UNI_HIDROGEO','MODELO_TIP','SUBMODELO','MODELO','N_POLIGONOS','N_INTERSECCIONES','AREA_KM2','PORC_MICRO']].rename(columns={
            'UNI_HIDROGEO':'Unidad hidrogeológica', 'MODELO_TIP':'Lito-Permeabilidad', 'SUBMODELO':'Submodelo', 'MODELO':'Modelo',
            'N_POLIGONOS':'N.º polígonos', 'N_INTERSECCIONES':'N.º intersecciones',
            'AREA_KM2':'Área (km²)', 'PORC_MICRO':'% microcuenca'})
        # Tabla HTML de ancho completo: las descripciones extensas hacen salto de línea.
        filas_html = []
        for _, fila in tabla.iterrows():
            color = COLORES.get(fila['Unidad hidrogeológica'], COLOR_SIN_CLASIFICACION)
            filas_html.append(
                '<tr>'
                f'<td><span class="hydro-dot" style="background:{color}"></span><strong>{html.escape(str(fila["Unidad hidrogeológica"]))}</strong></td>'
                f'<td>{html.escape(str(fila["Lito-Permeabilidad"]))}</td>'
                 f'<td>{html.escape(str(fila["Submodelo"]))}</td>'
                f'<td>{html.escape(str(fila["Modelo"]))}</td>'
                f'<td class="hydro-num">{float(fila["Área (km²)"]):.4f}</td>'
                f'<td class="hydro-num">{float(fila["% microcuenca"]):.2f} %</td>'
                '</tr>'
            )
        st.markdown('''<style>
        .hydro-table{width:100%;border-collapse:collapse;table-layout:fixed;font-size:.89rem}
        .hydro-table th,.hydro-table td{border:1px solid rgba(140,150,150,.3);padding:12px;vertical-align:top;text-align:left;overflow-wrap:anywhere;white-space:normal;line-height:1.55}
        .hydro-table th{background:rgba(140,150,150,.12)}
        .hydro-table th:nth-child(1){width:19%}
        .hydro-table th:nth-child(2){width:17%}
        .hydro-table th:nth-child(3){width:25%}
        .hydro-table th:nth-child(4){width:23%}
        .hydro-table th:nth-child(5){width:8%}
        .hydro-table th:nth-child(6){width:8%}
        .hydro-num{text-align:right!important;white-space:nowrap!important;font-variant-numeric:tabular-nums}
        .hydro-dot{display:inline-block;width:11px;height:11px;border-radius:2px;margin-right:7px}
        </style>''', unsafe_allow_html=True)
        encabezado = ('<table class="hydro-table"><thead><tr>'
                      '<th>Unidad hidrogeológica</th><th>Lito-Permeabilidad</th><th>Submodelo</th><th>Modelo</th>'
                      '<th>Área (km²)</th><th>% microcuenca</th>'
                      '</tr></thead><tbody>')
        st.markdown(encabezado + ''.join(filas_html) + '</tbody></table>', unsafe_allow_html=True)
        st.download_button('Descargar distribución CSV', data=tabla.to_csv(index=False).encode('utf-8-sig'),
                           file_name=f'hidrogeologia_micro_{mid}.csv', mime='text/csv', use_container_width=True)

    st.caption('Homologación: campo CLAS_HICRO del shapefile nacional distribuido por GEO GPS Perú. Fuente cartográfica original: GEOCATMIN — Mapa Hidrogeológico del Perú. Mapa Hidrogeológico Nacional (2003), escala 1:2 000 000.')

    with st.expander('Información técnica y control de calidad', expanded=False):
        st.write('Homologación: campo CLAS_HICRO del shapefile nacional distribuido por GEO GPS Perú. Fuente cartográfica original: GEOCATMIN — Mapa Hidrogeológico del Perú. Mapa Hidrogeológico Nacional, versión 2003, escala 1:2 000 000. Áreas calculadas mediante intersección espacial en EPSG:32718.')
        st.write('UNI_HIDROGEO determina el color. MODELO_TIP, SUBMODELO y MODELO se conservan como atributos descriptivos.')
        st.write('«Sin clasificación» significa atributo nulo; «Sin cobertura espacial» significa ausencia de intersección cartográfica. No se imputan categorías a superficies sin cobertura.')
        if not control.empty:
            st.dataframe(control, hide_index=True, use_container_width=True)
        st.write(f'Polígonos de intersección visualizados: {len(hidro):,}')
