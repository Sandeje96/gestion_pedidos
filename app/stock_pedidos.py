# -*- coding: utf-8 -*-
"""
Descuento y devolución de stock (litros + envases) al completar o "descompletar" un pedido.

Reglas:
- Al pasar a 'completado' se descuentan los litros del producto y los envases de la presentación.
- Si después deja de estar completado (vuelve a pendiente, se cancela, etc.) se devuelve
  exactamente lo que se descontó.
- Los envases nunca bloquean: si no alcanzan, el stock queda negativo y solo se avisa.
- Lo descontado queda anotado en el pedido (stock_descontado, litros_descontados, ...) para que
  la devolución sea exacta y para no descontar dos veces.
"""

import logging
import math

from sqlalchemy import func

from app import db
from app.models.envase import Envase, MovimientoEnvase
from app.models.movimiento_materia_prima import MovimientoMateriaPrima
from app.models.producto import Producto

logger = logging.getLogger(__name__)


# ── Envases ──────────────────────────────────────────────────────────────

def mover_envase(envase, delta, tipo, usuario_id=None, descripcion=None, pedido_id=None):
    """Suma (o resta) envases y registra el movimiento. Permite stock negativo."""
    anterior = envase.stock_actual or 0
    envase.stock_actual = anterior + int(delta)
    mov = MovimientoEnvase(
        envase_id=envase.id, tipo=tipo, cantidad=int(delta),
        stock_anterior=anterior, stock_resultante=envase.stock_actual,
        pedido_id=pedido_id, descripcion=descripcion, usuario_id=usuario_id,
    )
    db.session.add(mov)
    return mov


def envases_de_pedido(pedido):
    """(envase, cantidad entera) que usa el pedido, o (None, 0) si no tiene presentación."""
    if not pedido.presentacion or not pedido.cantidad_envases:
        return None, 0
    try:
        cantidad = float(pedido.cantidad_envases)
    except (TypeError, ValueError):
        return None, 0
    if cantidad <= 0:
        return None, 0
    envase = Envase.query.filter_by(presentacion=pedido.presentacion, activo=True).first()
    if not envase:
        return None, 0
    # 0,5 bidón usa un bidón entero
    return envase, int(math.ceil(cantidad - 1e-9))


# ── Litros ───────────────────────────────────────────────────────────────

def _producto_de_pedido(pedido):
    """Producto del pedido por id, o por nombre para pedidos viejos."""
    producto = db.session.get(Producto, pedido.producto_id) if pedido.producto_id else None
    if not producto and pedido.producto_nombre:
        producto = Producto.query.filter(
            func.lower(Producto.nombre) == pedido.producto_nombre.strip().lower()
        ).first()
        if producto:
            pedido.producto_id = producto.id
    return producto


def _mover_litros(producto, litros, usuario_id, descripcion):
    """Resta (litros < 0) o devuelve (litros > 0) stock del producto y de su materia prima vinculada.

    Devuelve cuántos litros se movieron realmente en el producto (el stock no baja de 0).
    """
    anterior = float(producto.stock_actual or 0)
    if litros < 0:
        producto.descontar_stock(-litros)
    else:
        producto.agregar_stock(litros)
    movido = float(producto.stock_actual or 0) - anterior

    mp = producto.get_materia_prima_vinculada()
    if mp and movido:
        mp_anterior = mp.stock_actual or 0
        if movido < 0:
            mp.descontar_stock(-movido)
        else:
            mp.agregar_stock(movido)
        producto.stock_actual = mp.stock_actual
        db.session.add(MovimientoMateriaPrima(
            materia_prima_id=mp.id, tipo='ajuste', cantidad=abs(movido),
            descripcion=descripcion, usuario_id=usuario_id or 1,
            stock_anterior=mp_anterior, stock_resultante=mp.stock_actual,
        ))
    return movido, anterior


# ── Completar / revertir ─────────────────────────────────────────────────

def al_completar(pedido, usuario_id=None):
    """Descuenta litros y envases. Llamar ANTES de pedido.marcar_como_completado().

    Devuelve info para mostrar (mismo formato que antes + datos de envases).
    """
    if pedido.stock_descontado:
        return {'ok': True, 'ya_descontado': True}

    # Pedido completado con el sistema anterior y vuelto atrás: los litros ya se habían descontado
    # y nunca se devolvieron, así que no se descuentan de nuevo.
    litros_ya_descontados = pedido.stock_descontado is None and pedido.fecha_completado is not None

    info = {'ok': False, 'motivo': 'Producto no encontrado en el catálogo'}
    producto = _producto_de_pedido(pedido)
    if producto:
        cantidad = float(pedido.cantidad or 0)
        if litros_ya_descontados:
            pedido.litros_descontados = cantidad
            pedido.stock_producto_id = producto.id
            info = {'ok': True, 'producto_nombre': producto.nombre, 'unidad': producto.unidad or '',
                    'stock_anterior': float(producto.stock_actual or 0),
                    'stock_nuevo': float(producto.stock_actual or 0), 'descontado': 0}
        elif cantidad > 0:
            movido, anterior = _mover_litros(producto, -cantidad, usuario_id,
                                             f'Despacho de Pedido #{pedido.id} ({producto.nombre})')
            pedido.litros_descontados = -movido
            pedido.stock_producto_id = producto.id
            info = {'ok': True, 'producto_nombre': producto.nombre, 'unidad': producto.unidad or '',
                    'stock_anterior': anterior, 'stock_nuevo': float(producto.stock_actual or 0),
                    'descontado': -movido}
    else:
        logger.warning(f'Pedido #{pedido.id}: no se encontró el producto para descontar litros')

    envase, n = envases_de_pedido(pedido)
    if envase and n:
        mover_envase(envase, -n, 'uso_pedido', usuario_id,
                     f'Pedido #{pedido.id} completado ({pedido.producto_nombre})', pedido.id)
        pedido.envase_descontado_id = envase.id
        pedido.envases_descontados = n
        info['envase'] = {'nombre': envase.nombre, 'cantidad': n, 'stock': envase.stock_actual,
                          'contado': envase.contado,
                          'falta': envase.contado and envase.stock_actual < 0}

    pedido.stock_descontado = True
    return info


def al_revertir(pedido, usuario_id=None, motivo='vuelto atrás'):
    """Devuelve lo descontado cuando un pedido deja de estar completado. Devuelve info o None."""
    if pedido.stock_descontado is False:
        return None
    info = {}

    if pedido.stock_descontado is None:
        # Completado con el sistema anterior: se habían descontado los litros (no los envases)
        litros = float(pedido.cantidad or 0)
        producto = _producto_de_pedido(pedido)
    else:
        litros = float(pedido.litros_descontados or 0)
        producto = db.session.get(Producto, pedido.stock_producto_id) if pedido.stock_producto_id else None

    if producto and litros > 0:
        _mover_litros(producto, litros, usuario_id, f'Pedido #{pedido.id} {motivo}: vuelven {litros:g} L')
        info['litros'] = {'producto_nombre': producto.nombre, 'cantidad': litros,
                          'stock': float(producto.stock_actual or 0)}

    if pedido.stock_descontado and pedido.envase_descontado_id and pedido.envases_descontados:
        envase = db.session.get(Envase, pedido.envase_descontado_id)
        if envase:
            mover_envase(envase, pedido.envases_descontados, 'reposicion_pedido', usuario_id,
                         f'Pedido #{pedido.id} {motivo}', pedido.id)
            info['envase'] = {'nombre': envase.nombre, 'cantidad': pedido.envases_descontados}

    pedido.stock_descontado = False
    pedido.litros_descontados = None
    pedido.stock_producto_id = None
    pedido.envase_descontado_id = None
    pedido.envases_descontados = None
    pedido.fecha_completado = None
    return info


def cambiar_estado(pedido, estado_anterior, usuario_id=None):
    """Aplica el stock según el cambio de estado ya hecho en pedido.estado.

    Completar: llamar a al_completar ANTES de marcar_como_completado (ver los callers).
    Esta función se ocupa del caso de salir de 'completado'.
    """
    if estado_anterior == 'completado' and pedido.estado != 'completado':
        return al_revertir(pedido, usuario_id, f'pasó a {pedido.estado}')
    return None


def mensaje_envase(info):
    """Texto corto para avisar a Fábrica cómo quedaron los envases."""
    env = (info or {}).get('envase')
    if not env:
        return None
    texto = f"Se usaron {env['cantidad']} × {env['nombre']}"
    if not env.get('contado'):
        return texto + ' (envase todavía sin recuento).'
    if env.get('falta'):
        return texto + f". ¡Atención! El stock de {env['nombre']} quedó en {env['stock']}: falta cargar compras o retornos."
    return texto + f". Quedan {env['stock']}."
