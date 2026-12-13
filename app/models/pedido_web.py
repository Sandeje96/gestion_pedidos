# -*- coding: utf-8 -*-
"""
Modelos PedidoWeb y PedidoWebItem - Pedidos que llegan desde la tienda online.

Circuito:
  1. La tienda envía el pedido por la API (llega con estado 'nuevo').
  2. VENTAS lo revisa: asocia un cliente del sistema, elige la presentación,
     asigna el monto de cada producto y marca los que no tienen stock.
  3. VENTAS descarga la proforma (PDF) y se la envía al cliente.
  4. VENTAS lo pasa a Fábrica: recién ahí se crean los Pedido normales.
     Un pedido web no puede llegar a Fábrica por ningún otro camino.
"""

from app import db
from datetime import datetime
from decimal import Decimal


# Tabla de conversión presentación -> litros (la misma que usa "Nuevo Pedido")
LITROS_POR_PRESENTACION = {
    '300ml': 0.30,
    '500ml': 0.50,
    '1litro': 1.00,
    '5litros': 5.00,
    '10litros': 10.00,
    '20litros': 20.00,
    '200litros': 200.00,
    '500litros': 500.00,
    '1000litros': 1000.00,
}

NOMBRE_PRESENTACION = {
    '300ml': '300 ml',
    '500ml': '500 ml',
    '1litro': '1 litro',
    '5litros': '5 litros',
    '10litros': '10 litros',
    '20litros': '20 litros',
    '200litros': '200 litros',
    '500litros': '500 litros',
    '1000litros': '1000 litros',
}

ESTADOS_PEDIDO_WEB = {
    'nuevo': 'Nuevo',
    'en_preparacion': 'En preparación',
    'proforma_lista': 'Proforma lista · esperando OK del cliente',
    'enviado_fabrica': 'Enviado a Fábrica',
    'descartado': 'Descartado',
}

# Estados en los que VENTAS todavía puede editar el pedido
ESTADOS_EDITABLES = ('nuevo', 'en_preparacion', 'proforma_lista')


class PedidoWeb(db.Model):
    """Pedido recibido desde la tienda online (encabezado)."""

    __tablename__ = 'pedidos_web'

    id = db.Column(db.Integer, primary_key=True)

    # Identificación en la tienda (sirve para no duplicar si la tienda reintenta el envío)
    origen_numero = db.Column(db.String(50), unique=True, nullable=False, index=True)
    origen_id = db.Column(db.Integer, nullable=True)

    # Datos tal como los escribió el cliente en la tienda
    web_nombre = db.Column(db.String(200), nullable=False)
    web_telefono = db.Column(db.String(100), nullable=True)
    web_direccion = db.Column(db.String(300), nullable=True)
    web_ciudad = db.Column(db.String(100), nullable=True)
    web_notas = db.Column(db.Text, nullable=True)

    # Cliente del sistema asociado por VENTAS (y uno sugerido por teléfono al recibirlo)
    cliente_id = db.Column(db.Integer, db.ForeignKey('clientes.id'), nullable=True, index=True)
    cliente_sugerido_id = db.Column(db.Integer, db.ForeignKey('clientes.id'), nullable=True)

    estado = db.Column(db.String(20), nullable=False, default='nuevo', index=True)
    notas_proforma = db.Column(db.Text, nullable=True)  # Texto opcional que sale en la proforma

    fecha_recibido = db.Column(db.DateTime, default=datetime.utcnow, nullable=False, index=True)
    fecha_actualizacion = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    fecha_proforma = db.Column(db.DateTime, nullable=True)          # Última descarga de la proforma
    fecha_enviado_fabrica = db.Column(db.DateTime, nullable=True)

    gestionado_por_id = db.Column(db.Integer, db.ForeignKey('usuarios.id'), nullable=True)

    cliente = db.relationship('Cliente', foreign_keys=[cliente_id])
    cliente_sugerido = db.relationship('Cliente', foreign_keys=[cliente_sugerido_id])
    gestionado_por = db.relationship('Usuario', foreign_keys=[gestionado_por_id])
    items = db.relationship('PedidoWebItem', backref='pedido_web', lazy=True,
                            cascade='all, delete-orphan', order_by='PedidoWebItem.id')

    def __repr__(self):
        return f'<PedidoWeb {self.origen_numero} - {self.estado}>'

    @property
    def estado_nombre(self):
        return ESTADOS_PEDIDO_WEB.get(self.estado, self.estado)

    @property
    def editable(self):
        return self.estado in ESTADOS_EDITABLES

    @property
    def items_con_stock(self):
        return [i for i in self.items if not i.sin_stock]

    @property
    def total(self):
        return sum((Decimal(str(i.monto)) for i in self.items_con_stock if i.monto is not None), Decimal('0'))

    @property
    def litros_pedidos(self):
        return sum(i.litros_pedidos or 0 for i in self.items)

    @property
    def items_ordenados(self):
        """Filas en orden de pantalla: cada fila del cliente seguida de sus otras presentaciones."""
        return sorted(self.items, key=lambda i: (i.grupo_id, i.id))

    def control_litros(self):
        """Por cada producto que pidió el cliente: litros pedidos vs. litros armados (sin los sin stock).

        Devuelve solo los que no coinciden: [{'nombre', 'pedidos', 'armados'}].
        """
        diferencias = []
        for original in self.items:
            if original.agregado_por_ventas:
                continue
            grupo = [i for i in self.items if i.grupo_id == original.id]
            if all(i.sin_stock for i in grupo):
                continue
            armados = sum((i.litros_finales or 0) for i in grupo if not i.sin_stock)
            if abs(armados - (original.litros_pedidos or 0)) > 0.001:
                diferencias.append({'nombre': original.nombre_mostrado,
                                    'pedidos': original.litros_pedidos, 'armados': round(armados, 2)})
        return diferencias

    def faltantes_proforma(self):
        """Lista de lo que falta completar para que la proforma esté lista."""
        faltan = []
        if not self.cliente_id:
            faltan.append('Asociar el pedido a un cliente del sistema.')
        con_stock = self.items_con_stock
        if not con_stock:
            faltan.append('Todos los productos están sin stock.')
        for item in con_stock:
            pendientes = []
            if not item.producto_id:
                pendientes.append('producto del sistema')
            if not item.presentacion:
                pendientes.append('presentación')
            if not item.cantidad_envases or float(item.cantidad_envases) <= 0:
                pendientes.append('envases')
            if item.precio_litro_mostrado is None:
                pendientes.append('precio por litro')
            if pendientes:
                lista = ', '.join(pendientes[:-1]) + (' y ' if len(pendientes) > 1 else '') + pendientes[-1]
                faltan.append(f'{item.nombre_mostrado}: {lista}.')
        return faltan

    def actualizar_estado_por_datos(self):
        """Pasa a 'proforma_lista' cuando está todo completo (solo mientras es editable)."""
        if not self.editable:
            return
        self.estado = 'proforma_lista' if not self.faltantes_proforma() else 'en_preparacion'

    def to_dict(self):
        return {
            'id': self.id,
            'origen_numero': self.origen_numero,
            'web_nombre': self.web_nombre,
            'web_telefono': self.web_telefono,
            'estado': self.estado,
            'estado_nombre': self.estado_nombre,
            'items': len(self.items),
            'litros_pedidos': self.litros_pedidos,
            'fecha_recibido': self.fecha_recibido.isoformat() if self.fecha_recibido else None,
        }


class PedidoWebItem(db.Model):
    """Producto dentro de un pedido web."""

    __tablename__ = 'pedidos_web_items'

    id = db.Column(db.Integer, primary_key=True)
    pedido_web_id = db.Column(db.Integer, db.ForeignKey('pedidos_web.id', ondelete='CASCADE'),
                              nullable=False, index=True)

    # Lo que pidió el cliente en la tienda
    producto_nombre_web = db.Column(db.String(200), nullable=False)
    litros_pedidos = db.Column(db.Integer, nullable=False)

    # Lo que completa VENTAS
    producto_id = db.Column(db.Integer, db.ForeignKey('productos.id'), nullable=True)
    presentacion = db.Column(db.String(20), nullable=True)
    cantidad_envases = db.Column(db.Numeric(10, 2), nullable=True)
    precio_litro = db.Column(db.Numeric(12, 2), nullable=True)  # Lo carga VENTAS
    monto = db.Column(db.Numeric(12, 2), nullable=True)   # Importe de la línea = precio por litro × litros
    sin_stock = db.Column(db.Boolean, default=False, nullable=False)

    # Filas que agrega VENTAS (p. ej. 201 L = 1 envase de 200 L + 1 de 1 L).
    # item_origen_id apunta a la fila original del cliente cuando es "otra presentación" del mismo producto.
    agregado_por_ventas = db.Column(db.Boolean, default=False, nullable=False)
    item_origen_id = db.Column(db.Integer, nullable=True)

    # Pedido de Fábrica creado a partir de este ítem (cuando se pasa a Fábrica)
    pedido_id = db.Column(db.Integer, db.ForeignKey('pedidos.id', ondelete='SET NULL'), nullable=True)

    producto = db.relationship('Producto')
    pedido = db.relationship('Pedido')

    @property
    def nombre_mostrado(self):
        return self.producto.nombre if self.producto else self.producto_nombre_web

    @property
    def litros_por_presentacion(self):
        return LITROS_POR_PRESENTACION.get(self.presentacion)

    @property
    def presentacion_nombre(self):
        return NOMBRE_PRESENTACION.get(self.presentacion, '')

    @property
    def grupo_id(self):
        """Las filas de 'otra presentación' se agrupan con la fila original del cliente."""
        return self.item_origen_id or self.id

    def calcular_monto(self):
        """Monto = precio por litro × litros de la fila (envases × presentación)."""
        litros = self.litros_finales
        if self.precio_litro is None or litros is None:
            self.monto = None
        else:
            self.monto = (Decimal(str(self.precio_litro)) * Decimal(str(litros))).quantize(Decimal('0.01'))
        return self.monto

    @property
    def precio_litro_mostrado(self):
        """Precio por litro; para filas viejas con monto cargado a mano, lo deduce del monto."""
        if self.precio_litro is not None:
            return self.precio_litro
        litros = self.litros_finales
        if self.monto is not None and litros:
            return (Decimal(str(self.monto)) / Decimal(str(litros))).quantize(Decimal('0.01'))
        return None

    @property
    def litros_finales(self):
        """Litros según presentación × envases (lo que se enviaría a Fábrica)."""
        factor = self.litros_por_presentacion
        if factor is None or self.cantidad_envases is None:
            return None
        return round(float(self.cantidad_envases) * factor, 4)

    def __repr__(self):
        return f'<PedidoWebItem {self.producto_nombre_web} x {self.litros_pedidos} L>'
