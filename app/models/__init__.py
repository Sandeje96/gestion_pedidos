# -*- coding: utf-8 -*-
"""
Modelos de la aplicacion.
Aqui se importan todos los modelos para facilitar su uso.
"""

from app.models.usuario import Usuario
from app.models.cliente import Cliente
from app.models.pedido import Pedido
from app.models.producto import Producto
from app.models.mensaje_pedido import MensajePedido
from app.models.produccion import ProduccionDiaria
from app.models.boleta import Boleta, PagoBoleta
from app.models.gasto_repartidor import GastoRepartidor
from app.models.materia_prima import MateriaPrima
from app.models.formulacion_producto import FormulacionProducto
from app.models.movimiento_materia_prima import MovimientoMateriaPrima
from app.models.formulacion_materia_prima import FormulacionMateriaPrima
from app.models.cierre_ruta import CierreRuta
from app.models.personal import Personal, RegistroAsistencia
from app.models.pedido_web import PedidoWeb, PedidoWebItem
from app.models.ingreso_manual import IngresoManual
from app.models.envase import Envase, MovimientoEnvase

__all__ = [
    'Usuario', 'Cliente', 'Pedido', 'Producto', 'MensajePedido',
    'ProduccionDiaria', 'Boleta', 'PagoBoleta', 'GastoRepartidor',
    'MateriaPrima', 'FormulacionProducto', 'MovimientoMateriaPrima',
    'FormulacionMateriaPrima', 'CierreRuta', 'Personal', 'RegistroAsistencia',
    'PedidoWeb', 'PedidoWebItem', 'IngresoManual', 'Envase', 'MovimientoEnvase',
]

