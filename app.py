from pathlib import Path
import hashlib
import html
import sqlite3
import unicodedata

import pandas as pd
import geopandas as gpd
import streamlit as st
import folium
import altair as alt
from folium.plugins import Fullscreen
from streamlit_folium import st_folium
from shapely.geometry import Point
from preparar_datos import preparar_datos
preparar_datos()


st.set_page_config(page_title='Visor geológico por microcuenca', page_icon='🗺️', layout='wide', initial_sidebar_state='expanded')

@st.cache_resource
def rutas():
    here = Path(__file__).resolve()
    for folder in (here.parent, *here.parents):
        ins = folder / '01_Insumos' / 'TB_MICROCUENCAS.gpkg'
        e2 = folder / '03_Resultados' / 'ETAPA_2_CARACTERIZACION_SIMPLE'
        if ins.exists() and (e2 / 'BD_GEOLOGIA_MICROCUENCAS.sqlite').exists():
            return ins, e2
    # Permite guardar el script directamente en ETAPA_2_CARACTERIZACION_SIMPLE
    e2 = here.parent
    ins = here.parents[2] / '01_Insumos' / 'TB_MICROCUENCAS.gpkg'
    if ins.exists() and (e2 / 'BD_GEOLOGIA_MICROCUENCAS.sqlite').exists():
        return ins, e2
    raise FileNotFoundError('No se encontraron los insumos. Guarda este archivo en ETAPA_2_CARACTERIZACION_SIMPLE.')

try:
    MICRO, E2 = rutas()
except Exception as exc:
    st.error(str(exc))
    st.stop()
BD = E2 / 'BD_GEOLOGIA_MICROCUENCAS.sqlite'
GEOM = E2 / 'GEOLOGIA_MICROCUENCAS.gpkg'
CAPA = 'GEOLOGIA_MICROCUENCAS'

for ruta in (MICRO, BD, GEOM):
    if not ruta.exists():
        st.error(f'Archivo no encontrado: {ruta}')
        st.stop()

ALIAS = {'A_Huallaga': 'Alto Huallaga', 'Canete': 'Cañete', 'Chillon': 'Chillón', 'Lurin': 'Lurín', 'Perene': 'Perené', 'Rimac': 'Rímac'}

@st.cache_data(show_spinner='Cargando inventario de microcuencas...')
def inventario(path, mtime):
    import fiona
    frames = []
    capas = {}
    for layer in fiona.listlayers(path):
        if not layer.startswith('Microcuencas_'):
            continue
        nombre = layer.replace('Microcuencas_', '')
        nombre = ALIAS.get(nombre, nombre.replace('_', ' '))
        capas[nombre] = layer
        # Leer únicamente identificadores, sin geometrías
        df = gpd.read_file(path, layer=layer, ignore_geometry=True)
        if 'ID_MICRO' not in df:
            continue
        df = df[['ID_MICRO']].copy()
        df['ID_MICRO'] = pd.to_numeric(df['ID_MICRO'], errors='coerce')
        df = df.dropna(subset=['ID_MICRO'])
        df['ID_MICRO'] = df['ID_MICRO'].astype('int64')
        df['UH'] = nombre
        frames.append(df)
    if not frames:
        raise ValueError('No se encontraron capas de microcuencas.')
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
    # Simplificación EXCLUSIVAMENTE visual
    g.geometry = g.geometry.simplify(tolerancia, preserve_topology=True)
    return g.to_crs(4326)

@st.cache_data(show_spinner=False, max_entries=100)
def microcuenca_detalle(path, mtime, layer, mid):
    # Filtro de lectura por ID_MICRO, sin cargar todas las geometrías de la UH
    import pyogrio
    g = pyogrio.read_dataframe(path, layer=layer, where=f'ID_MICRO = {int(mid)}')
    if g.crs is None:
        raise ValueError('La microcuenca no tiene CRS.')
    return g

@st.cache_data(show_spinner=False, max_entries=100)
def resumen_micro(path, mtime, mid):
    with sqlite3.connect(path) as conn:
        return pd.read_sql_query('''
            SELECT ETIQUETA, UNIDAD, LITOLOGIA, ESCALA, FUENTE,
                   N_POLIGONOS, N_INTERSECCIONES, AREA_KM2, PORC_MICRO
            FROM TB_RESUMEN_GEOLOGIA
            WHERE ID_MICRO = ?
            ORDER BY AREA_KM2 DESC
        ''', conn, params=(int(mid),))

@st.cache_data(show_spinner=False, max_entries=100)
def control_micro(path, mtime, mid):
    with sqlite3.connect(path) as conn:
        return pd.read_sql_query('SELECT * FROM TB_CONTROL_GEOLOGIA WHERE ID_MICRO = ?', conn, params=(int(mid),))

@st.cache_data(show_spinner='Cargando geología seleccionada...', max_entries=40)
def geologia_micro(path, mtime, mid):
    import pyogrio
    # WHERE reduce la lectura: no se carga el GeoPackage completo de 307 MB
    g = pyogrio.read_dataframe(path, layer=CAPA, where=f'ID_MICRO = {int(mid)}')
    if not g.empty and g.crs is None:
        raise ValueError('La capa geológica no tiene CRS.')
    return g

PALETA = ['#B77843','#568CA5','#A89B56','#C97D70','#658B72','#9076A5','#D4A95C','#7F9BA3','#B58C82','#6980B4','#A4A66B','#8E7D65','#6A9F9D','#BD8BBD','#B6A17D','#7794C0','#C7A37B','#6B8473']

def normalizar_campo(valor):
    """Normalización únicamente para asignar colores; no altera los atributos."""
    if pd.isna(valor) or str(valor).strip().lower() in ('', 'nan', 'none', 'null'):
        return 'Sin información'
    return str(valor).strip()


def clave_geologica(etiqueta, unidad, litologia, escala, fuente):
    """Clave idéntica para polígonos y filas del resumen."""
    try:
        escala_txt = str(int(float(escala))) if pd.notna(escala) else 'Sin información'
    except (TypeError, ValueError):
        escala_txt = normalizar_campo(escala)
    return ' | '.join([
        normalizar_campo(etiqueta), normalizar_campo(unidad),
        normalizar_campo(litologia), escala_txt, normalizar_campo(fuente)
    ])


def color_clave(clave):
    norm = unicodedata.normalize('NFKD', str(clave).casefold())
    norm = ''.join(x for x in norm if not unicodedata.combining(x))
    return PALETA[int(hashlib.md5(norm.encode('utf-8')).hexdigest()[:8], 16) % len(PALETA)]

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
.geo-detail{width:100%;table-layout:fixed;border-collapse:collapse;font-size:.85rem}
.geo-detail th,.geo-detail td{white-space:normal;overflow-wrap:anywhere;vertical-align:top;padding:8px;border:1px solid rgba(140,150,150,.3)}
.geo-detail th:nth-child(1){width:8%}.geo-detail th:nth-child(2){width:23%}.geo-detail th:nth-child(3){width:33%}.geo-detail th:nth-child(4){width:7%}.geo-detail th:nth-child(5){width:10%}.geo-detail th:nth-child(6){width:6%}.geo-detail th:nth-child(7){width:7%}.geo-detail th:nth-child(8){width:6%}
</style>''', unsafe_allow_html=True)

st.title('Visor geológico por microcuenca')
st.caption('Caracterización geológica · INGEMMET 1:50 000 y 1:100 000 · Geometrías de análisis EPSG:32718')

try:
    micros, capas = inventario(str(MICRO), MICRO.stat().st_mtime)
except Exception as exc:
    st.exception(exc)
    st.stop()

uhs = sorted(capas.keys())
if 'geo_uh_actual' not in st.session_state:
    st.session_state.geo_uh_actual = 'Huaura' if 'Huaura' in uhs else uhs[0]
if 'geo_id_actual' not in st.session_state:
    st.session_state.geo_id_actual = None
if 'geo_vista_detalle' not in st.session_state:
    st.session_state.geo_vista_detalle = False

with st.sidebar:
    st.header('Consulta')
    uh = st.selectbox('Unidad hidrográfica', uhs, key='geo_uh_actual')
    ids = sorted(micros.loc[micros.UH == uh, 'ID_MICRO'].unique().tolist())
    st.caption(f'{len(ids):,} microcuencas disponibles')
    buscar = st.text_input('Buscar ID_MICRO', placeholder='Ej. 200005')
    if st.button('Buscar microcuenca', use_container_width=True):
        try:
            mid_buscado = int(buscar.strip())
            if mid_buscado in ids:
                st.session_state.geo_id_actual = mid_buscado
                st.session_state.geo_vista_detalle = True
                st.rerun()
            else:
                st.warning('El ID no pertenece a la unidad hidrográfica seleccionada.')
        except ValueError:
            st.warning('Introduce un identificador numérico.')
    if st.button('Mostrar todas las microcuencas', use_container_width=True):
        st.session_state.geo_vista_detalle = False
        st.session_state.geo_id_actual = None
        st.rerun()
    st.divider()
    st.subheader('Cartografía')
    base = st.selectbox('Mapa base', list(TILES), index=0)
    st.caption('Los mapas base requieren internet; la geología y las microcuencas se leen de archivos locales.')
    st.divider()
    st.caption('Haz clic sobre una microcuenca en el mapa general o utiliza el buscador.')

if st.session_state.geo_id_actual not in ids:
    st.session_state.geo_id_actual = None
    st.session_state.geo_vista_detalle = False

if not st.session_state.geo_vista_detalle:
    st.subheader(f'Microcuencas de {uh}')
    st.caption('Haz clic dentro de una microcuenca para abrir su ficha geológica.')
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
    mapa.fit_bounds([[miny,minx],[maxy,maxx]])
    evento = st_folium(mapa, height=660, use_container_width=True,
                       key=f'geo_general_{uh}_{base}', returned_objects=['last_object_clicked'])
    click = evento.get('last_object_clicked') if evento else None
    if click and 'lat' in click and 'lng' in click:
        punto = Point(click['lng'], click['lat'])
        posibles = general[general.geometry.intersects(punto)]
        if not posibles.empty:
            st.session_state.geo_id_actual = int(posibles.iloc[0]['ID_MICRO'])
            st.session_state.geo_vista_detalle = True
            st.rerun()
    st.caption('Los límites del mapa general se simplifican solo para visualización; los datos originales permanecen intactos.')
else:
    mid = int(st.session_state.geo_id_actual)
    try:
        micro = microcuenca_detalle(str(MICRO), MICRO.stat().st_mtime, capas[uh], mid)
        resumen = resumen_micro(str(BD), BD.stat().st_mtime, mid)
        control = control_micro(str(BD), BD.stat().st_mtime, mid)
        geo = geologia_micro(str(GEOM), GEOM.stat().st_mtime, mid)
    except Exception as exc:
        st.exception(exc)
        st.stop()
    if micro.empty:
        st.warning('No se encontró la geometría de la microcuenca.')
        st.stop()
    area = float(micro.to_crs(32718).geometry.area.sum() / 1e6)
    cobertura = float(control.iloc[0]['COBERTURA_PCT']) if not control.empty else float(resumen['PORC_MICRO'].sum())
    st.subheader(f'Microcuenca {mid} · {uh}')
    c1, c2, c3 = st.columns(3)
    c1.metric('Área de microcuenca', f'{area:,.3f} km²')
    c2.metric('Clasificaciones geológicas', f'{len(resumen):,}')
    c3.metric('Cobertura geológica acumulada', f'{cobertura:.2f} %')
    if cobertura > 100.01:
        st.warning('La cobertura acumulada supera el 100 % por superposiciones presentes en la cartografía de entrada. Los porcentajes no son superficies exclusivas.')

    if not resumen.empty:
        resumen = resumen.copy()
        for col in ['ETIQUETA','UNIDAD','LITOLOGIA','FUENTE']:
            resumen[col] = resumen[col].fillna('Sin información').astype(str)
        resumen['CLAVE'] = resumen.apply(lambda r: clave_geologica(r['ETIQUETA'], r['UNIDAD'], r['LITOLOGIA'], r['ESCALA'], r['FUENTE']), axis=1)
        resumen['COLOR'] = resumen['CLAVE'].map(color_clave)
        resumen['NOMBRE'] = resumen['UNIDAD']
        # Evitar etiquetas ambiguas para nombres de unidad repetidos
        repetidos = resumen['NOMBRE'].duplicated(keep=False)
        resumen.loc[repetidos, 'NOMBRE'] = resumen.loc[repetidos, 'UNIDAD'] + ' (' + resumen.loc[repetidos, 'ETIQUETA'] + ')'
        resumen['NOMBRE'] = [f'{n} [{i+1}]' if resumen['NOMBRE'].duplicated(keep=False).iloc[i] else n for i,n in enumerate(resumen['NOMBRE'])]
        resumen['PORC_TEXTO'] = resumen['PORC_MICRO'].map(lambda x: f'{x:.2f} %')
        resumen['ORDEN'] = range(len(resumen))

    colores_resumen = dict(zip(resumen['CLAVE'], resumen['COLOR'])) if not resumen.empty else {}

    mapa_col, datos_col = st.columns([1.20,1.15], gap='medium')
    with mapa_col:
        st.markdown('#### Mapa temático geológico')
        mapa = crear_mapa(base)
        if not geo.empty:
            geo = geo.to_crs(4326)
            for _, r in geo.iterrows():
                et = str(r.get('ETIQUETA') or 'Sin información')
                un = str(r.get('UNIDAD') or 'Sin información')
                li = str(r.get('LITOLOGIA') or 'Sin información')
                fu = str(r.get('FUENTE') or 'Sin información')
                clave = clave_geologica(r.get('ETIQUETA'), r.get('UNIDAD'), r.get('LITOLOGIA'), r.get('ESCALA'), r.get('FUENTE'))
                color = colores_resumen.get(clave, color_clave(clave))
                area_g = float(r['AREA_KM2'])
                porc = float(r['PORC_MICRO'])
                tooltip = (f'<b>Unidad:</b> {html.escape(un)}<br><b>Etiqueta:</b> {html.escape(et)}<br>'
                           f'<b>Litología:</b> {html.escape(li)}<br><b>Escala:</b> {html.escape(str(r.get("ESCALA")))}<br>'
                           f'<b>Fuente:</b> {html.escape(fu)}<br><b>Área:</b> {area_g:.4f} km² · <b>Porcentaje:</b> {porc:.2f}%')
                folium.GeoJson(
                    r.geometry.__geo_interface__,
                    style_function=lambda f, c=color: {'fillColor':c,'fillOpacity':0.78,'color':'#4a5358','weight':0.7},
                    highlight_function=lambda f: {'weight':2.2,'color':'#172c43','fillOpacity':0.92},
                    tooltip=folium.Tooltip(tooltip, sticky=True, style='font-size:13px;max-width:380px;'),
                    popup=folium.Popup(tooltip, max_width=420),
                ).add_to(mapa)
        limite = micro.to_crs(4326)
        for g in limite.geometry:
            folium.GeoJson(g.__geo_interface__, name='Límite de microcuenca',
                           style_function=lambda f: {'fillOpacity':0,'color':'#202f39','weight':3},
                           interactive=False).add_to(mapa)
        minx,miny,maxx,maxy = limite.total_bounds
        dx,dy = max(maxx-minx,0.002), max(maxy-miny,0.002)
        mapa.fit_bounds([[miny-dy*0.14,minx-dx*0.14],[maxy+dy*0.14,maxx+dx*0.14]])
        st_folium(mapa, height=625, use_container_width=True,
                  key=f'geo_detalle_{mid}_{base}', returned_objects=[])
        st.caption('Pasa el cursor sobre los polígonos para consultar unidad, litología, fuente, área y porcentaje.')

    with datos_col:
        st.markdown('#### Distribución geológica')
        if resumen.empty:
            st.info('No se encontraron unidades geológicas para esta microcuenca.')
        else:
            # Dominio adaptativo para los casos que exceden 100 %
            max_por = float(resumen['PORC_MICRO'].max())
            limite_x = max(113, max_por * 1.20 + 3)
            orden = resumen['NOMBRE'].tolist()
            barras = alt.Chart(resumen).mark_bar(size=24, cornerRadiusEnd=3).encode(
                x=alt.X('PORC_MICRO:Q', title='Porcentaje de microcuenca (%)', scale=alt.Scale(domain=[0,limite_x])),
                y=alt.Y('NOMBRE:N', sort=orden, title=None, axis=alt.Axis(labelLimit=330,labelFontSize=12)),
                color=alt.Color('CLAVE:N', scale=alt.Scale(domain=list(colores_resumen.keys()), range=list(colores_resumen.values())), legend=None),
                tooltip=[alt.Tooltip('UNIDAD:N',title='Unidad'),alt.Tooltip('ETIQUETA:N',title='Etiqueta'),
                         alt.Tooltip('LITOLOGIA:N',title='Litología'),alt.Tooltip('FUENTE:N',title='Fuente'),
                         alt.Tooltip('AREA_KM2:Q',format='.4f',title='Área (km²)'),
                         alt.Tooltip('PORC_MICRO:Q',format='.2f',title='Porcentaje (%)')]
            )
            etiquetas = alt.Chart(resumen).mark_text(align='left',baseline='middle',dx=7,fontSize=12,fontWeight='bold').encode(
                x=alt.X('PORC_MICRO:Q',scale=alt.Scale(domain=[0,limite_x])),
                y=alt.Y('NOMBRE:N',sort=orden),text='PORC_TEXTO:N',color=alt.value('#B7C2CC')
            )
            grafico = (barras+etiquetas).properties(height=max(280,len(resumen)*48)).configure_view(strokeWidth=0)
            st.altair_chart(grafico, use_container_width=True)
            with st.expander('Leyenda y distribución', expanded=True):
                for _,r in resumen.iterrows():
                    st.markdown(f'<div class="legend-row"><span class="legend-swatch" style="background:{r["COLOR"]}"></span><span>{html.escape(r["UNIDAD"])} · <small>{html.escape(r["ETIQUETA"])} · {html.escape(r["FUENTE"])}</small> — <b>{r["PORC_MICRO"]:.2f}%</b></span></div>',unsafe_allow_html=True)
    if not resumen.empty:
        st.markdown('#### Detalle de unidades geológicas')
        st.caption('Distribución por unidad, litología y fuente cartográfica.')
        tabla = resumen[['ETIQUETA','UNIDAD','LITOLOGIA','ESCALA','FUENTE','N_POLIGONOS','AREA_KM2','PORC_MICRO']].rename(columns={
            'ETIQUETA':'Etiqueta','UNIDAD':'Unidad geológica','LITOLOGIA':'Litología',
            'ESCALA':'Escala','FUENTE':'Fuente','N_POLIGONOS':'N.º polígonos',
            'AREA_KM2':'Área (km²)','PORC_MICRO':'% microcuenca'})
        vista = tabla.copy()
        vista['Área (km²)'] = vista['Área (km²)'].map(lambda x: f'{x:.4f}')
        vista['% microcuenca'] = vista['% microcuenca'].map(lambda x: f'{x:.2f}')
        st.markdown(vista.to_html(index=False, escape=True, classes='geo-detail'), unsafe_allow_html=True)
        st.download_button('Descargar distribución CSV', data=tabla.to_csv(index=False).encode('utf-8-sig'),
                           file_name=f'geologia_micro_{mid}.csv', mime='text/csv',use_container_width=True)

    with st.expander('Información técnica y control de calidad', expanded=False):
        st.write('Fuente cartográfica: INGEMMET 1:50 000 y 1:100 000. Las áreas se calcularon a partir de intersecciones en EPSG:32718.')
        st.write('Las superposiciones entre polígonos se conservan. Los porcentajes y áreas son acumulados y pueden superar el 100 %; no representan clases mutuamente excluyentes.')
        if not control.empty:
            st.dataframe(control, hide_index=True, use_container_width=True)
        st.write(f'Polígonos de intersección visualizados: {len(geo):,}')
