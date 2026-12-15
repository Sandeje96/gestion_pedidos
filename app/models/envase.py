# -*- coding: utf-8 -*-
"""
Stock de envases (botellas, bidones, tambores, contenedores): uno por presentación.

- Baja sola cuando Fábrica marca un pedido como completado (usa la presentación y los envases del pedido).
- Vuelve si ese pedido deja de estar completado (por ejemplo, se marcó por error).
- Sube con compras y con retornos (bidones de 20 L y tambores de 200 L que vuelve el repartidor).
- Nunca bloquea nada: si no alcanza, el stock queda en negativo y se avisa.
"""

from app import db
from datetime import datetime


# (presentación, nombre, retornable) en el orden en que se muestran
ENVASES_BASE = [
    ('300ml', 'Botella 300 ml', False),
    ('500ml', 'Botella 500 ml', False),
    ('1litro', 'Botella 1 L', False),
    ('5litros', 'Bidón 5 L', False),
    ('10litros', 'Bidón 10 L', False),
    ('20litros', 'Bidón 20 L', True),
    ('200litros', 'Tambor 200 L', True),
    ('500litros', 'Contenedor 500 L', False),
    ('1000litros', 'Contenedor 1000 L', False),
]

TIPOS_MOVIMIENTO_ENVASE = {
    'recuento': 'Recuento',
    'compra': 'Compra',
    'retorno': 'Retorno del reparto',
    'uso_pedido': 'Usado en pedido',
    'reposicion_pedido': 'Vuelto por pedido revertido',
    'ajuste': 'Ajuste',
}


class Envase(db.Model):
    __tablename__ = 'envases'

    id = db.Column(db.Integer, primary_key=True)
    presentacion = db.Column(db.String(20), nullable=False, unique=True, index=True)
    nombre = db.Column(db.String(60), nullable=False)
    orden = db.Column(db.Integer, nullable=False, default=0)
    retornable = db.Column(db.Boolean, nullable=False, default=False)

    stock_actual = db.Column(db.Integer, nullable=False, default=0)
    stock_minimo = db.Column(db.Integer, nullable=False, default=0)

    # Hasta que se carga el primer recuento, el número no es confiable y se muestra "Sin contar"
    contado = db.Column(db.Boolean, nullable=False, default=False)
    fecha_recuento = db.Column(db.DateTime, nullable=True)

    activo = db.Column(db.Boolean, nullable=False, default=True)
    fecha_actualizacion = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    movimientos = db.relationship('MovimientoEnvase', backref='envase', lazy='dynamic',
                                  cascade='all, delete-orphan',
                                  order_by='MovimientoEnvase.fecha.desc()')

    @property
    def estado(self):
        """'sin_contar', 'sin_stock', 'bajo' u 'ok' (para colores y avisos)."""
        if not self.contado:
            return 'sin_contar'
        if self.stock_actual <= 0:
            return 'sin_stock'
        if self.stock_minimo and self.stock_actual <= self.stock_minimo:
            return 'bajo'
        return 'ok'

    def __repr__(self):
        return f'<Envase {self.nombre}: {self.stock_actual}>'


class MovimientoEnvase(db.Model):
    __tablename__ = 'movimientos_envase'

    id = db.Column(db.Integer, primary_key=True)
    envase_id = db.Column(db.Integer, db.ForeignKey('envases.id'), nullable=False, index=True)
    tipo = db.Column(db.String(25), nullable=False, index=True)
    cantidad = db.Column(db.Integer, nullable=False)          # + entra / - sale
    stock_anterior = db.Column(db.Integer, nullable=True)
    stock_resultante = db.Column(db.Integer, nullable=True)
    # Sin clave foránea a propósito: borrar un pedido no tiene que romper el historial
    pedido_id = db.Column(db.Integer, nullable=True, index=True)
    descripcion = db.Column(db.String(300), nullable=True)
    usuario_id = db.Column(db.Integer, db.ForeignKey('usuarios.id'), nullable=True)
    fecha = db.Column(db.DateTime, default=datetime.utcnow, nullable=False, index=True)

    usuario = db.relationship('Usuario', foreign_keys=[usuario_id])

    @property
    def tipo_label(self):
        return TIPOS_MOVIMIENTO_ENVASE.get(self.tipo, self.tipo)

    def __repr__(self):
        return f'<MovimientoEnvase {self.tipo} {self.cantidad:+d}>'
