# -*- coding: utf-8 -*-
"""
Modelo IngresoManual - Ingresos de dinero que Gerencia carga a mano
(ventas directas, cobros fuera de ruta, reintegros, etc.).
Se suman a los ingresos del Tablero Financiero.
"""

from app import db
from datetime import datetime, date


class IngresoManual(db.Model):
    __tablename__ = 'ingresos_manuales'

    id = db.Column(db.Integer, primary_key=True)
    fecha = db.Column(db.Date, nullable=False, default=date.today, index=True)
    categoria = db.Column(db.String(60), nullable=False, index=True)
    concepto = db.Column(db.String(255), nullable=False)
    monto = db.Column(db.Numeric(12, 2), nullable=False, default=0)
    medio_pago = db.Column(db.String(50), nullable=False, default='efectivo')  # efectivo / transferencia / cheque
    comprobante_nro = db.Column(db.String(100), nullable=True)
    notas = db.Column(db.Text, nullable=True)

    creado_por_id = db.Column(db.Integer, db.ForeignKey('usuarios.id'), nullable=True)
    fecha_creacion = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    creado_por = db.relationship('Usuario', foreign_keys=[creado_por_id])

    CATEGORIAS_LABELS = {
        'venta_directa': 'Venta directa / mostrador',
        'cobro_cliente': 'Cobro a cliente (fuera de ruta)',
        'venta_web': 'Venta de la tienda online',
        'reintegro': 'Reintegro / devolución',
        'otros': 'Otros ingresos',
    }
    MEDIOS_PAGO = ('efectivo', 'transferencia', 'cheque')

    @property
    def categoria_label(self):
        return self.CATEGORIAS_LABELS.get(self.categoria, self.categoria)

    def __repr__(self):
        return f'<IngresoManual #{self.id} {self.concepto} ${self.monto}>'
