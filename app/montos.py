# -*- coding: utf-8 -*-
"""Lectura de montos escritos a mano en formato argentino."""

import re
from decimal import Decimal, InvalidOperation


def a_decimal(valor):
    """Convierte '12.500,50' / '12500.50' / '45.000' / '$ 12500' a Decimal. Vacío -> None.

    Lanza ValueError si no es un número válido o si es negativo.
    """
    texto = (valor or '').strip().replace('$', '').replace(' ', '')
    if not texto:
        return None
    if ',' in texto:
        # 12.500,50 -> 12500.50
        texto = texto.replace('.', '').replace(',', '.')
    elif re.fullmatch(r'\d{1,3}(\.\d{3})+', texto):
        # 45.000 / 1.250.000 -> punto de miles
        texto = texto.replace('.', '')
    try:
        numero = Decimal(texto)
    except InvalidOperation:
        raise ValueError(valor)
    if not numero.is_finite() or numero < 0:
        raise ValueError(valor)
    return numero.quantize(Decimal('0.01'))
