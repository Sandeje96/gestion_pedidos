# -*- coding: utf-8 -*-
"""
Generación de la proforma en PDF para los pedidos web.

Incluye el logo de MUNDOLIMP, los datos del cliente, el detalle de productos con su
precio por litro, monto y el total. Los productos sin stock figuran como "Sin stock" y no suman al total.
"""

import io
import os
from datetime import datetime, timedelta
from decimal import Decimal
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_RIGHT, TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (
    SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, Image, KeepTogether,
)

# Colores tomados del logo
AZUL = colors.HexColor('#0B5394')
AZUL_CLARO = colors.HexColor('#E8F1FA')
MAGENTA = colors.HexColor('#D6007A')
GRIS = colors.HexColor('#6B7280')
GRIS_CLARO = colors.HexColor('#F3F4F6')
BORDE = colors.HexColor('#D1D5DB')

LOGO = os.path.join(os.path.dirname(__file__), 'static', 'img', 'logo_mundolimp.png')


def _pesos(valor):
    """$ 1.234,50 (formato argentino)."""
    texto = f'{Decimal(str(valor)):,.2f}'
    return '$ ' + texto.replace(',', 'X').replace('.', ',').replace('X', '.')


def _numero(valor):
    """Número sin decimales innecesarios, con coma decimal."""
    texto = f'{float(valor):,.2f}'.rstrip('0').rstrip('.')
    return texto.replace(',', 'X').replace('.', ',').replace('X', '.')


def _p(texto, estilo):
    return Paragraph(escape(str(texto or '')), estilo)


def generar_proforma_pdf(pedido_web):
    """Devuelve un BytesIO con la proforma del pedido web."""
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer, pagesize=A4,
        leftMargin=16 * mm, rightMargin=16 * mm, topMargin=14 * mm, bottomMargin=18 * mm,
        title=f'Proforma {pedido_web.origen_numero}', author='MUNDOLIMP',
    )
    ancho = A4[0] - doc.leftMargin - doc.rightMargin

    base = ParagraphStyle('base', fontName='Helvetica', fontSize=9.5, leading=12.5, textColor=colors.HexColor('#111827'))
    chico = ParagraphStyle('chico', parent=base, fontSize=8.5, leading=11, textColor=GRIS)
    etiqueta = ParagraphStyle('etiqueta', parent=base, fontName='Helvetica-Bold', fontSize=7.5, leading=10,
                              textColor=GRIS)
    titulo = ParagraphStyle('titulo', parent=base, fontName='Helvetica-Bold', fontSize=22, leading=26,
                            textColor=AZUL, alignment=TA_RIGHT)
    derecha = ParagraphStyle('derecha', parent=base, alignment=TA_RIGHT)
    derecha_chico = ParagraphStyle('derecha_chico', parent=chico, alignment=TA_RIGHT)
    cliente_nombre = ParagraphStyle('cliente_nombre', parent=base, fontName='Helvetica-Bold', fontSize=13, leading=16)
    celda = ParagraphStyle('celda', parent=base, fontSize=9.5, leading=12)
    celda_bold = ParagraphStyle('celda_bold', parent=celda, fontName='Helvetica-Bold')
    celda_der = ParagraphStyle('celda_der', parent=celda, alignment=TA_RIGHT)
    celda_gris = ParagraphStyle('celda_gris', parent=celda, textColor=GRIS, fontName='Helvetica-Oblique')
    celda_gris_der = ParagraphStyle('celda_gris_der', parent=celda_gris, alignment=TA_RIGHT)
    encabezado = ParagraphStyle('encabezado', parent=celda, fontName='Helvetica-Bold', fontSize=8.5,
                                textColor=colors.white)
    encabezado_der = ParagraphStyle('encabezado_der', parent=encabezado, alignment=TA_RIGHT)

    ahora_arg = datetime.utcnow() - timedelta(hours=3)
    cliente = pedido_web.cliente
    historia = []

    # ── Encabezado: logo + PROFORMA ──
    logo = Image(LOGO, width=62 * mm, height=62 * mm / 3) if os.path.exists(LOGO) else _p('MUNDOLIMP', titulo)
    datos_doc = [
        Paragraph('PROFORMA', titulo),
        Spacer(1, 2),
        Paragraph(f'N° <b>{escape(pedido_web.origen_numero)}</b>', derecha),
        Paragraph(f'Fecha: {ahora_arg.strftime("%d/%m/%Y")}', derecha),
    ]
    cab = Table([[logo, datos_doc]], colWidths=[ancho * 0.55, ancho * 0.45])
    cab.setStyle(TableStyle([
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('LEFTPADDING', (0, 0), (-1, -1), 0), ('RIGHTPADDING', (0, 0), (-1, -1), 0),
    ]))
    historia += [cab, Spacer(1, 6)]

    # Línea de color
    linea = Table([['', '']], colWidths=[ancho * 0.8, ancho * 0.2], rowHeights=[2.2])
    linea.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (0, 0), AZUL), ('BACKGROUND', (1, 0), (1, 0), MAGENTA),
        ('LEFTPADDING', (0, 0), (-1, -1), 0), ('RIGHTPADDING', (0, 0), (-1, -1), 0),
        ('TOPPADDING', (0, 0), (-1, -1), 0), ('BOTTOMPADDING', (0, 0), (-1, -1), 0),
    ]))
    historia += [linea, Spacer(1, 10)]

    # ── Datos del cliente ──
    telefono = (cliente.telefono if cliente and cliente.telefono else pedido_web.web_telefono) or ''
    direccion = (cliente.direccion if cliente and cliente.direccion else pedido_web.web_direccion) or ''
    bloque_cliente = [
        Paragraph('CLIENTE', etiqueta),
        _p(cliente.nombre if cliente else pedido_web.web_nombre, cliente_nombre),
    ]
    if telefono:
        bloque_cliente.append(_p(f'Tel.: {telefono}', base))
    if direccion:
        bloque_cliente.append(_p(f'Dirección: {direccion}', base))

    bloque_pedido = [
        Paragraph('PEDIDO', etiqueta),
        _p(f'Pedido web {pedido_web.origen_numero}', base),
        _p(f'Recibido el {(pedido_web.fecha_recibido - timedelta(hours=3)).strftime("%d/%m/%Y")}', chico),
    ]
    caja = Table([[bloque_cliente, bloque_pedido]], colWidths=[ancho * 0.64, ancho * 0.36])
    caja.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, -1), AZUL_CLARO),
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('LEFTPADDING', (0, 0), (-1, -1), 10), ('RIGHTPADDING', (0, 0), (-1, -1), 10),
        ('TOPPADDING', (0, 0), (-1, -1), 8), ('BOTTOMPADDING', (0, 0), (-1, -1), 9),
        ('LINEBEFORE', (1, 0), (1, 0), 0.6, BORDE),
    ]))
    historia += [caja, Spacer(1, 14)]

    # ── Detalle de productos ──
    filas = [[
        Paragraph('PRODUCTO', encabezado),
        Paragraph('PRESENTACIÓN', encabezado),
        Paragraph('ENVASES', encabezado_der),
        Paragraph('LITROS', encabezado_der),
        Paragraph('$ x LITRO', encabezado_der),
        Paragraph('IMPORTE', encabezado_der),
    ]]
    estilos_tabla = [
        ('BACKGROUND', (0, 0), (-1, 0), AZUL),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('TOPPADDING', (0, 0), (-1, -1), 6), ('BOTTOMPADDING', (0, 0), (-1, -1), 6),
        ('LEFTPADDING', (0, 0), (-1, -1), 6), ('RIGHTPADDING', (0, 0), (-1, -1), 6),
        ('LINEBELOW', (0, 1), (-1, -1), 0.4, BORDE),
    ]

    hay_sin_stock = False
    for i, item in enumerate(pedido_web.items_ordenados, start=1):
        if item.sin_stock:
            hay_sin_stock = True
            filas.append([
                _p(item.nombre_mostrado, celda_gris),
                _p(item.presentacion_nombre or '—', celda_gris),
                _p('—', celda_gris_der),
                _p(_numero(item.litros_finales) if item.litros_finales else f'{item.litros_pedidos}', celda_gris_der),
                _p('—', celda_gris_der),
                Paragraph('<font color="#D6007A"><b>Sin stock</b></font>', celda_der),
            ])
            estilos_tabla.append(('BACKGROUND', (0, i), (-1, i), GRIS_CLARO))
        else:
            filas.append([
                _p(item.nombre_mostrado, celda_bold),
                _p(item.presentacion_nombre, celda),
                _p(_numero(item.cantidad_envases), celda_der),
                _p(_numero(item.litros_finales), celda_der),
                _p(_pesos(item.precio_litro_mostrado) if item.precio_litro_mostrado is not None else '—', celda_der),
                _p(_pesos(item.monto), celda_der),
            ])

    tabla = Table(filas, colWidths=[ancho * 0.31, ancho * 0.16, ancho * 0.11, ancho * 0.11, ancho * 0.14, ancho * 0.17],
                  repeatRows=1)
    tabla.setStyle(TableStyle(estilos_tabla))
    historia += [tabla, Spacer(1, 8)]

    # ── Total ──
    total = Table([[
        Paragraph('TOTAL', ParagraphStyle('tl', parent=base, fontName='Helvetica-Bold', fontSize=11,
                                          textColor=colors.white, alignment=TA_RIGHT)),
        Paragraph(_pesos(pedido_web.total), ParagraphStyle('tv', parent=base, fontName='Helvetica-Bold', fontSize=14,
                                                           leading=17, textColor=colors.white, alignment=TA_RIGHT)),
    ]], colWidths=[ancho * 0.25, ancho * 0.25], hAlign='RIGHT')
    total.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, -1), AZUL),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('TOPPADDING', (0, 0), (-1, -1), 7), ('BOTTOMPADDING', (0, 0), (-1, -1), 8),
        ('RIGHTPADDING', (0, 0), (-1, -1), 8),
        ('LINEBEFORE', (0, 0), (0, 0), 3, MAGENTA),
    ]))
    historia += [KeepTogether([total]), Spacer(1, 14)]

    # ── Notas ──
    notas = []
    if pedido_web.notas_proforma:
        notas.append(_p(pedido_web.notas_proforma, base))
        notas.append(Spacer(1, 4))
    if hay_sin_stock:
        notas.append(Paragraph('Los productos marcados como <b>Sin stock</b> no están incluidos en el total.', chico))
    notas.append(Paragraph('Documento no válido como factura.', chico))
    historia += notas

    def pie(canvas, documento):
        canvas.saveState()
        canvas.setStrokeColor(BORDE)
        canvas.setLineWidth(0.5)
        canvas.line(doc.leftMargin, 12 * mm, A4[0] - doc.rightMargin, 12 * mm)
        canvas.setFont('Helvetica', 7.5)
        canvas.setFillColor(GRIS)
        canvas.drawString(doc.leftMargin, 8 * mm, 'MUNDOLIMP · Productos de limpieza y cosmética para el automotor')
        canvas.drawRightString(A4[0] - doc.rightMargin, 8 * mm, f'Página {documento.page}')
        canvas.restoreState()

    doc.build(historia, onFirstPage=pie, onLaterPages=pie)
    buffer.seek(0)
    return buffer
