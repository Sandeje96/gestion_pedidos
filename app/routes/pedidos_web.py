# -*- coding: utf-8 -*-
"""
Blueprint de Pedidos Web (pedidos que llegan desde la tienda online).

- API (sin sesión, protegida con clave):  POST /api/pedidos-web
- Panel de VENTAS:                          /ventas/pedidos-web/...

Un pedido web solo llega a Fábrica cuando VENTAS lo pasa desde acá.
"""

import hmac
import os
import re
import unicodedata
from datetime import datetime
from decimal import Decimal, InvalidOperation

from flask import Blueprint, render_template, redirect, url_for, flash, request, jsonify, current_app, send_file
from flask_login import current_user

from app import db, socketio
from app.models.cliente import Cliente
from app.models.pedido import Pedido
from app.models.producto import Producto
from app.models.pedido_web import (
    PedidoWeb, PedidoWebItem, LITROS_POR_PRESENTACION, NOMBRE_PRESENTACION, ESTADOS_PEDIDO_WEB,
)
from app.routes.ventas import vendedor_requerido
from app.montos import a_decimal

pedidos_web_bp = Blueprint('pedidos_web', __name__)

RUTAS_CLIENTE = ['Ruta 14', 'Ruta 12', 'Corrientes', 'Posadas']


# ─────────────────────────────────────────────
# Utilidades
# ─────────────────────────────────────────────

def _normalizar(texto):
    """Mayúsculas, sin tildes y con espacios simples (para comparar nombres)."""
    texto = unicodedata.normalize('NFKD', texto or '').encode('ascii', 'ignore').decode()
    return re.sub(r'\s+', ' ', texto).strip().upper()


def _solo_digitos(texto):
    return re.sub(r'\D', '', texto or '')


def _buscar_producto(nombre_web, productos_norm):
    """Busca el producto del catálogo por nombre: primero exacto, después por prefijo único."""
    objetivo = _normalizar(nombre_web)
    if not objetivo:
        return None
    exactos = [p for n, p in productos_norm if n == objetivo]
    if exactos:
        return exactos[0]
    prefijo = [p for n, p in productos_norm if n.startswith(objetivo + ' ')]
    return prefijo[0] if len(prefijo) == 1 else None


def _sugerir_cliente(telefono):
    """Cliente activo cuyo teléfono termina en los mismos 6 dígitos (solo como sugerencia).

    Se comparan los últimos 6 dígitos porque el mismo celular se escribe de muchas formas
    (+54 9 3764 123456, 3764 15-123456, 15123456...). Solo se sugiere si hay un único candidato.
    """
    digitos = _solo_digitos(telefono)
    if len(digitos) < 6:
        return None
    final = digitos[-6:]
    candidatos = [
        c for c in Cliente.query.filter(Cliente.activo == True, Cliente.telefono.isnot(None)).all()
        if len(_solo_digitos(c.telefono)) >= 6 and _solo_digitos(c.telefono).endswith(final)
    ]
    return candidatos[0] if len(candidatos) == 1 else None


def _a_decimal(valor):
    """Convierte '12.500,50' / '12500.50' / '12500' a Decimal. Vacío -> None."""
    return a_decimal(valor)


def _hora_arg(dt):
    from datetime import timedelta
    return dt - timedelta(hours=3) if dt else None


@pedidos_web_bp.app_context_processor
def _contador_pedidos_web():
    """Cantidad de pedidos web NUEVOS (que VENTAS todavía no guardó) para el aviso del menú."""
    try:
        if current_user.is_authenticated and current_user.es_vendedor():
            pendientes = PedidoWeb.query.filter_by(estado='nuevo').count()
            return {'pedidos_web_pendientes': pendientes}
    except Exception:
        db.session.rollback()
    return {'pedidos_web_pendientes': 0}


# ─────────────────────────────────────────────
# API: recepción de pedidos desde la tienda
# ─────────────────────────────────────────────

@pedidos_web_bp.route('/api/pedidos-web', methods=['POST'])
def api_recibir_pedido_web():
    clave_configurada = os.environ.get('CATALOGO_API_KEY', '')
    if not clave_configurada:
        return jsonify({'ok': False, 'error': 'Integración no configurada (falta CATALOGO_API_KEY).'}), 503

    clave_recibida = request.headers.get('X-API-Key', '')
    if not hmac.compare_digest(clave_recibida.encode(), clave_configurada.encode()):
        return jsonify({'ok': False, 'error': 'Clave inválida.'}), 401

    data = request.get_json(silent=True) or {}
    numero = str(data.get('numero') or '').strip()[:50]
    cliente_data = data.get('cliente') or {}
    items_data = data.get('items') or []

    nombre = str(cliente_data.get('nombre') or '').strip()[:200]
    if not numero or not nombre or not isinstance(items_data, list) or not items_data:
        return jsonify({'ok': False, 'error': 'Faltan datos: número, nombre del cliente o productos.'}), 400

    origen_id = data.get('id') if isinstance(data.get('id'), int) else None

    # Si la tienda reintenta el envío, no se duplica. Pero si el número coincide con
    # OTRO pedido de la tienda (distinto id), se rechaza para que no se pierda en silencio.
    existente = PedidoWeb.query.filter_by(origen_numero=numero).first()
    if existente:
        if existente.origen_id and origen_id and existente.origen_id != origen_id:
            return jsonify({'ok': False, 'error': f'El número {numero} ya existe para otro pedido web.'}), 409
        return jsonify({'ok': True, 'id': existente.id, 'duplicado': True})

    items_validos = []
    for item in items_data:
        nombre_producto = str((item or {}).get('producto_nombre') or '').strip()[:200]
        litros = (item or {}).get('litros')
        try:
            litros = int(str(litros).strip())
        except (TypeError, ValueError):
            litros = 0
        if not nombre_producto or litros < 1:
            return jsonify({'ok': False, 'error': f'Producto o litros inválidos: {item!r}'}), 400
        items_validos.append((nombre_producto, litros))

    try:
        productos_norm = [(_normalizar(p.nombre), p) for p in Producto.query.all()]
        sugerido = _sugerir_cliente(cliente_data.get('telefono'))

        pedido_web = PedidoWeb(
            origen_numero=numero,
            origen_id=origen_id,
            web_nombre=nombre,
            web_telefono=str(cliente_data.get('telefono') or '').strip()[:100] or None,
            web_direccion=str(cliente_data.get('direccion') or '').strip()[:300] or None,
            web_ciudad=str(cliente_data.get('ciudad') or '').strip()[:100] or None,
            web_notas=str(cliente_data.get('notas') or '').strip() or None,
            cliente_sugerido_id=sugerido.id if sugerido else None,
            estado='nuevo',
        )
        db.session.add(pedido_web)

        for nombre_producto, litros in items_validos:
            producto = _buscar_producto(nombre_producto, productos_norm)
            pedido_web.items.append(PedidoWebItem(
                producto_nombre_web=nombre_producto,
                litros_pedidos=litros,
                producto_id=producto.id if producto else None,
            ))

        db.session.commit()
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f'Error guardando pedido web {numero}: {e}')
        # Si otro envío simultáneo ya lo guardó, se informa como duplicado
        existente = PedidoWeb.query.filter_by(origen_numero=numero).first()
        if existente:
            return jsonify({'ok': True, 'id': existente.id, 'duplicado': True})
        return jsonify({'ok': False, 'error': 'Error al guardar el pedido.'}), 500

    try:
        socketio.emit('pedido_web_nuevo', {'pedido_web': pedido_web.to_dict()}, namespace='/')
    except Exception:
        pass

    return jsonify({'ok': True, 'id': pedido_web.id, 'duplicado': False}), 201


# ─────────────────────────────────────────────
# Panel de VENTAS
# ─────────────────────────────────────────────

@pedidos_web_bp.route('/ventas/pedidos-web')
@vendedor_requerido
def lista():
    filtro = request.args.get('estado', 'pendientes')
    query = PedidoWeb.query
    if filtro == 'pendientes':
        query = query.filter(PedidoWeb.estado.in_(['nuevo', 'en_preparacion', 'proforma_lista']))
    elif filtro in ESTADOS_PEDIDO_WEB:
        query = query.filter(PedidoWeb.estado == filtro)

    pedidos = query.order_by(PedidoWeb.fecha_recibido.desc()).limit(300).all()

    contadores = {
        'pendientes': PedidoWeb.query.filter(
            PedidoWeb.estado.in_(['nuevo', 'en_preparacion', 'proforma_lista'])).count(),
        'enviado_fabrica': PedidoWeb.query.filter_by(estado='enviado_fabrica').count(),
        'descartado': PedidoWeb.query.filter_by(estado='descartado').count(),
        'nuevos': PedidoWeb.query.filter_by(estado='nuevo').count(),
    }

    return render_template(
        'ventas/pedidos_web.html',
        title='Pedidos Web',
        pedidos=pedidos,
        filtro=filtro,
        contadores=contadores,
        hora_arg=_hora_arg,
    )


@pedidos_web_bp.route('/ventas/pedidos-web/<int:pedido_web_id>', methods=['GET', 'POST'])
@vendedor_requerido
def detalle(pedido_web_id):
    pedido_web = PedidoWeb.query.get_or_404(pedido_web_id)

    if request.method == 'POST':
        accion = request.form.get('accion', 'guardar')

        if accion == 'reabrir':
            if pedido_web.estado == 'descartado':
                pedido_web.estado = 'en_preparacion'
                pedido_web.actualizar_estado_por_datos()
                db.session.commit()
                flash('Pedido web reabierto.', 'info')
            return redirect(url_for('pedidos_web.detalle', pedido_web_id=pedido_web.id))

        if not pedido_web.editable:
            flash('Este pedido ya no se puede modificar.', 'warning')
            return redirect(url_for('pedidos_web.detalle', pedido_web_id=pedido_web.id))

        if accion == 'descartar':
            pedido_web.estado = 'descartado'
            pedido_web.gestionado_por_id = current_user.id
            db.session.commit()
            flash(f'Pedido web {pedido_web.origen_numero} descartado.', 'info')
            return redirect(url_for('pedidos_web.lista'))

        # Guardar los datos del formulario (también antes de proforma o de pasar a Fábrica)
        errores = _guardar_formulario(pedido_web)
        if errores:
            db.session.rollback()
            for e in errores:
                flash(e, 'danger')
            return redirect(url_for('pedidos_web.detalle', pedido_web_id=pedido_web.id))

        # Agregar / quitar filas (se guarda primero lo que había escrito)
        ancla = ''
        if accion.startswith('agregar:') or accion == 'agregar_producto':
            nuevo = PedidoWebItem(pedido_web_id=pedido_web.id, litros_pedidos=0, agregado_por_ventas=True)
            if accion.startswith('agregar:'):
                origen = next((i for i in pedido_web.items
                               if str(i.id) == accion.split(':', 1)[1] and not i.agregado_por_ventas), None)
                if origen is None:
                    flash('No se encontró la fila a la que agregar otra presentación.', 'warning')
                    return redirect(url_for('pedidos_web.detalle', pedido_web_id=pedido_web.id))
                nuevo.item_origen_id = origen.id
                nuevo.producto_nombre_web = origen.producto_nombre_web
                nuevo.producto_id = origen.producto_id
                nuevo.precio_litro = origen.precio_litro
            else:
                nuevo.producto_nombre_web = 'Agregado por VENTAS'
            pedido_web.items.append(nuevo)
            db.session.flush()
            ancla = f'#fila-{nuevo.id}'
        elif accion.startswith('quitar:'):
            item = next((i for i in pedido_web.items if str(i.id) == accion.split(':', 1)[1]), None)
            if item is None or not item.agregado_por_ventas:
                flash('Solo se pueden quitar las filas que agregó VENTAS. Para un producto del cliente usá "Sin stock".', 'warning')
                return redirect(url_for('pedidos_web.detalle', pedido_web_id=pedido_web.id))
            pedido_web.items.remove(item)
            db.session.delete(item)
            db.session.flush()

        pedido_web.gestionado_por_id = current_user.id
        pedido_web.actualizar_estado_por_datos()
        db.session.commit()

        if ancla or accion.startswith('quitar:'):
            return redirect(url_for('pedidos_web.detalle', pedido_web_id=pedido_web.id) + ancla)

        if accion == 'proforma':
            faltan = pedido_web.faltantes_proforma()
            if faltan:
                flash('Para descargar la proforma falta: ' + ' '.join(faltan), 'warning')
                return redirect(url_for('pedidos_web.detalle', pedido_web_id=pedido_web.id))
            return redirect(url_for('pedidos_web.detalle', pedido_web_id=pedido_web.id, descargar=1))

        if accion == 'fabrica':
            return _pasar_a_fabrica(pedido_web)

        flash('Cambios guardados.', 'success')
        return redirect(url_for('pedidos_web.detalle', pedido_web_id=pedido_web.id))

    # GET
    if pedido_web.estado == 'nuevo':
        # Al abrirlo por primera vez queda "en preparación"
        pedido_web.estado = 'en_preparacion'
        pedido_web.actualizar_estado_por_datos()
        db.session.commit()

    productos = Producto.query.order_by(Producto.nombre).all()
    clientes = Cliente.query.filter(
        Cliente.activo == True, Cliente.ruta != 'SUCURSALES'
    ).order_by(Cliente.nombre).all()

    return render_template(
        'ventas/pedido_web_detalle.html',
        title=f'Pedido Web {pedido_web.origen_numero}',
        pw=pedido_web,
        productos=productos,
        clientes=clientes,
        presentaciones=NOMBRE_PRESENTACION,
        litros_por_presentacion=LITROS_POR_PRESENTACION,
        rutas=RUTAS_CLIENTE,
        faltantes=pedido_web.faltantes_proforma(),
        hora_arg=_hora_arg,
        descargar=request.args.get('descargar') == '1',
    )


def _guardar_formulario(pedido_web):
    """Aplica el formulario del detalle al pedido. Devuelve una lista de errores."""
    errores = []

    cliente_id = request.form.get('cliente_id', type=int)
    if cliente_id:
        cliente = Cliente.query.get(cliente_id)
        if not cliente or not cliente.activo:
            errores.append('El cliente elegido no existe o está inactivo.')
        else:
            pedido_web.cliente_id = cliente.id
    else:
        pedido_web.cliente_id = None

    pedido_web.notas_proforma = (request.form.get('notas_proforma') or '').strip() or None

    for item in pedido_web.items:
        prefijo = f'item_{item.id}_'
        producto_id = request.form.get(prefijo + 'producto_id', type=int)
        item.producto_id = producto_id if producto_id and Producto.query.get(producto_id) else None

        presentacion = request.form.get(prefijo + 'presentacion') or None
        item.presentacion = presentacion if presentacion in LITROS_POR_PRESENTACION else None

        envases_txt = request.form.get(prefijo + 'envases', '')
        try:
            envases = _a_decimal(envases_txt)
            item.cantidad_envases = envases if envases and envases > 0 else None
        except ValueError:
            errores.append(f'{item.nombre_mostrado}: cantidad de envases inválida ("{envases_txt}").')

        precio_txt = request.form.get(prefijo + 'precio_litro', '')
        try:
            item.precio_litro = _a_decimal(precio_txt)
        except ValueError:
            errores.append(f'{item.nombre_mostrado}: precio por litro inválido ("{precio_txt}").')

        # El monto no se escribe a mano: precio por litro × litros de la fila
        item.calcular_monto()

        item.sin_stock = request.form.get(prefijo + 'sin_stock') == 'on'

    return errores


def _pasar_a_fabrica(pedido_web):
    """Crea los Pedido de Fábrica a partir del pedido web (solo los productos con stock)."""
    faltan = pedido_web.faltantes_proforma()
    if faltan:
        flash('No se puede pasar a Fábrica todavía. Falta: ' + ' '.join(faltan), 'warning')
        return redirect(url_for('pedidos_web.detalle', pedido_web_id=pedido_web.id))

    nota_fabrica = f'Pedido web {pedido_web.origen_numero}'
    creados = []
    try:
        for item in pedido_web.items_con_stock:
            factor = LITROS_POR_PRESENTACION[item.presentacion]
            envases = float(item.cantidad_envases)
            pedido = Pedido(
                cliente_id=pedido_web.cliente_id,
                producto_id=item.producto_id,
                producto_nombre=item.producto.nombre,
                cantidad=round(envases * factor, 4),
                unidad='litros',
                presentacion=item.presentacion,
                cantidad_envases=envases,
                litros_por_presentacion=factor,
                estado='pendiente',
                destinatario='fabrica',
                monto=item.monto,
                precio_litro=item.precio_litro_mostrado,
                notas_vendedor=nota_fabrica,
                notas_administracion=pedido_web.web_notas,
                modificado=False,
                visto_por_fabrica=False,
                esperando_contestacion=False,
            )
            db.session.add(pedido)
            db.session.flush()
            item.pedido_id = pedido.id
            creados.append(pedido)

        pedido_web.estado = 'enviado_fabrica'
        pedido_web.fecha_enviado_fabrica = datetime.utcnow()
        pedido_web.gestionado_por_id = current_user.id
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        flash(f'Error al pasar el pedido a Fábrica: {e}', 'danger')
        return redirect(url_for('pedidos_web.detalle', pedido_web_id=pedido_web.id))

    for pedido in creados:
        try:
            socketio.emit('nuevo_pedido', {'pedido': pedido.to_dict()}, namespace='/')
        except Exception:
            pass

    flash(f'✅ Pedido web {pedido_web.origen_numero} enviado a Fábrica: '
          f'{len(creados)} pedido(s) para {pedido_web.cliente.nombre}.', 'success')
    return redirect(url_for('pedidos_web.lista'))


@pedidos_web_bp.route('/ventas/pedidos-web/<int:pedido_web_id>/eliminar', methods=['POST'])
@vendedor_requerido
def eliminar(pedido_web_id):
    """Elimina definitivamente un pedido web (útil para borrar pruebas).

    Si ya se pasó a Fábrica y se marca 'tambien_fabrica', también se borran los pedidos
    de Fábrica que creó, pero solo los que siguen pendientes (sin empezar y sin archivar).
    Los que Fábrica ya empezó o archivó no se tocan.
    """
    pedido_web = PedidoWeb.query.get_or_404(pedido_web_id)
    numero = pedido_web.origen_numero
    volver = request.form.get('volver') or 'pendientes'

    pedidos_fabrica = [i.pedido for i in pedido_web.items if i.pedido is not None]
    borrar_fabrica = request.form.get('tambien_fabrica') == '1'
    borrados, conservados = [], []
    if borrar_fabrica:
        for pedido in pedidos_fabrica:
            if pedido.estado == 'pendiente' and not pedido.archivado:
                borrados.append((pedido.id, pedido.cliente_id))
            else:
                conservados.append(pedido)

    db.session.delete(pedido_web)
    db.session.flush()
    for pedido_id, _ in borrados:
        pedido = db.session.get(Pedido, pedido_id)
        if pedido is not None:
            db.session.delete(pedido)
    db.session.commit()

    for pedido_id, cliente_id in borrados:
        socketio.emit('pedido_eliminado', {'pedido_id': pedido_id, 'cliente_id': cliente_id}, namespace='/')

    msg = f'Pedido web {numero} eliminado.'
    if borrados:
        msg += f' También se borraron {len(borrados)} pedido(s) de Fábrica.'
    elif pedidos_fabrica and not borrar_fabrica:
        msg += f' Los {len(pedidos_fabrica)} pedido(s) que ya estaban en Fábrica siguen en el Panel de Ventas.'
    if conservados:
        msg += (f' {len(conservados)} pedido(s) de Fábrica NO se borraron porque Fábrica ya los empezó o archivó; '
                'si hace falta, eliminalos desde el Panel de Ventas.')
    flash(msg, 'warning' if conservados else 'success')
    if volver not in ('pendientes', 'enviado_fabrica', 'descartado'):
        volver = 'pendientes'
    return redirect(url_for('pedidos_web.lista', estado=volver))


@pedidos_web_bp.route('/ventas/pedidos-web/<int:pedido_web_id>/crear-cliente', methods=['POST'])
@vendedor_requerido
def crear_cliente(pedido_web_id):
    """Crea un cliente nuevo con los datos del pedido web y lo asocia."""
    pedido_web = PedidoWeb.query.get_or_404(pedido_web_id)
    if not pedido_web.editable:
        flash('Este pedido ya no se puede modificar.', 'warning')
        return redirect(url_for('pedidos_web.detalle', pedido_web_id=pedido_web.id))

    nombre = (request.form.get('nombre') or '').strip()
    ruta = request.form.get('ruta')
    if not nombre or ruta not in RUTAS_CLIENTE:
        flash('Para crear el cliente hace falta el nombre y la ruta.', 'danger')
        return redirect(url_for('pedidos_web.detalle', pedido_web_id=pedido_web.id))

    cliente = Cliente(
        nombre=nombre[:200],
        telefono=(request.form.get('telefono') or '').strip()[:50] or None,
        direccion=(request.form.get('direccion') or '').strip()[:300] or None,
        ruta=ruta,
        notas=f'Creado desde el pedido web {pedido_web.origen_numero}',
        creado_por_id=current_user.id,
    )
    db.session.add(cliente)
    db.session.flush()
    pedido_web.cliente_id = cliente.id
    pedido_web.actualizar_estado_por_datos()
    db.session.commit()
    flash(f'Cliente "{cliente.nombre}" creado en {cliente.ruta} y asociado al pedido.', 'success')
    return redirect(url_for('pedidos_web.detalle', pedido_web_id=pedido_web.id))


@pedidos_web_bp.route('/ventas/pedidos-web/<int:pedido_web_id>/proforma.pdf')
@vendedor_requerido
def proforma_pdf(pedido_web_id):
    pedido_web = PedidoWeb.query.get_or_404(pedido_web_id)
    faltan = pedido_web.faltantes_proforma()
    if faltan:
        flash('Para descargar la proforma falta: ' + ' '.join(faltan), 'warning')
        return redirect(url_for('pedidos_web.detalle', pedido_web_id=pedido_web.id))

    from app.proforma_pdf import generar_proforma_pdf
    pdf = generar_proforma_pdf(pedido_web)

    pedido_web.fecha_proforma = datetime.utcnow()
    db.session.commit()

    nombre_archivo = f'Proforma {pedido_web.origen_numero} - {pedido_web.cliente.nombre}.pdf'
    nombre_archivo = re.sub(r'[^\w\-. ]', '', nombre_archivo, flags=re.UNICODE)
    return send_file(pdf, mimetype='application/pdf', as_attachment=True, download_name=nombre_archivo)
