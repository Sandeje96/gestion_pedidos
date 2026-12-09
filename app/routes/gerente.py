# -*- coding: utf-8 -*-
"""
Blueprint para el panel de Gerencia.
"""

from flask import Blueprint, render_template, redirect, url_for, flash, request, jsonify
from flask_login import login_required, current_user
from app import db
from app.models.producto import Producto
from app.models.materia_prima import MateriaPrima
from app.models.formulacion_producto import FormulacionProducto
from app.models.formulacion_materia_prima import FormulacionMateriaPrima
from app.models.movimiento_materia_prima import MovimientoMateriaPrima
from app.models.produccion import ProduccionDiaria
from app.models.cierre_ruta import CierreRuta
from app.models.boleta import PagoBoleta
from app.models.gasto_repartidor import GastoRepartidor
from app.models.gasto_general import GastoGeneral
from app.models.ingreso_manual import IngresoManual
from app.montos import a_decimal
from app.models.usuario import Usuario
from app.forms.gasto_general_forms import GastoGeneralForm
from datetime import datetime, date, timedelta
from functools import wraps
from decimal import Decimal, InvalidOperation
from sqlalchemy import func
import os
import json
import urllib.request
import urllib.parse
import urllib.error

# Crear el Blueprint
gerente_bp = Blueprint('gerente', __name__)


def gerente_requerido(f):
    """
    Decorador para verificar que el usuario sea Gerente.
    """
    @wraps(f)
    @login_required
    def decorated_function(*args, **kwargs):
        if not current_user.es_gerente():
            flash('No tienes permisos para acceder a esta sección', 'danger')
            return redirect(url_for('index'))
        return f(*args, **kwargs)
    return decorated_function


def gerente_o_admin_requerido(f):
    """
    Decorador para verificar que el usuario sea Gerente o Administración.
    """
    @wraps(f)
    @login_required
    def decorated_function(*args, **kwargs):
        if not (current_user.es_gerente() or current_user.es_administracion()):
            flash('No tienes permisos para acceder a esta sección', 'danger')
            return redirect(url_for('index'))
        return f(*args, **kwargs)
    return decorated_function


# ─────────────────────────────────────────────
# DASHBOARD
# ─────────────────────────────────────────────

@gerente_bp.route('/dashboard')
@gerente_requerido
def dashboard():
    """
    Panel principal de Gerencia: accesos rápidos a todas las secciones,
    agrupados por área. Solo calcula un dato: cuántas materias primas tienen stock bajo.
    """
    mp_todas = MateriaPrima.query.filter_by(activo=True).all()
    mp_stock_bajo = sum(1 for mp in mp_todas if mp.stock_bajo)

    return render_template(
        'gerente/dashboard.html',
        title='Panel de Gerencia',
        mp_stock_bajo=mp_stock_bajo
    )


@gerente_bp.route('/pedidos-ventas')
@gerente_requerido
def pedidos_ventas():
    """Panel de Ventas en modo solo lectura: pedidos por ruta con litros y dinero."""
    from app.routes.ventas import datos_panel_ventas
    return render_template('ventas/dashboard.html', title='Pedidos de Ventas',
                           solo_lectura=True, **datos_panel_ventas())


# ─────────────────────────────────────────────
# MATERIAS PRIMAS
# ─────────────────────────────────────────────

@gerente_bp.route('/materias-primas')
@gerente_o_admin_requerido
def materias_primas():
    """Lista de todas las materias primas activas."""
    mps_raw = MateriaPrima.query.filter_by(activo=True).order_by(MateriaPrima.nombre).all()

    def orden_stock(mp):
        stock = float(mp.stock_actual or 0)
        minimo = float(mp.stock_minimo or 0)
        if stock > 0 and stock < minimo:
            return 0  # Stock bajo (naranja/rojo)
        elif stock == 0:
            return 1  # Sin stock (cero)
        else:
            return 2  # Stock OK (verde)

    mps = sorted(mps_raw, key=orden_stock)
    return render_template('gerente/materias_primas.html', title='Materias Primas', mps=mps)


@gerente_bp.route('/materias-primas/nueva', methods=['GET', 'POST'])
@gerente_o_admin_requerido
def nueva_materia_prima():
    """Formulario para registrar una nueva materia prima."""
    productos = Producto.query.filter_by(disponible=True).order_by(Producto.nombre).all()

    if request.method == 'POST':
        nombre = request.form.get('nombre', '').strip()
        descripcion = request.form.get('descripcion', '').strip()
        unidad = request.form.get('unidad', '').strip()
        stock_minimo_str = request.form.get('stock_minimo', '0').strip()
        producto_id = request.form.get('producto_id', type=int) or None

        # Validaciones
        if not nombre or not unidad:
            flash('El nombre y la unidad son obligatorios.', 'danger')
            return render_template('gerente/nueva_materia_prima.html', title='Nueva Materia Prima', productos=productos)

        if MateriaPrima.query.filter_by(nombre=nombre).first():
            flash(f'Ya existe una materia prima con el nombre "{nombre}".', 'danger')
            return render_template('gerente/nueva_materia_prima.html', title='Nueva Materia Prima', productos=productos)

        try:
            stock_minimo = Decimal(stock_minimo_str) if stock_minimo_str else Decimal('0')
        except InvalidOperation:
            flash('El stock mínimo debe ser un número válido.', 'danger')
            return render_template('gerente/nueva_materia_prima.html', title='Nueva Materia Prima', productos=productos)

        mp = MateriaPrima(
            nombre=nombre,
            descripcion=descripcion or None,
            unidad=unidad,
            stock_minimo=stock_minimo,
            stock_actual=Decimal('0'),
            producto_id=producto_id,
            activo=True
        )
        db.session.add(mp)
        db.session.commit()
        flash(f'Materia prima "{nombre}" registrada correctamente.', 'success')
        return redirect(url_for('gerente.materias_primas'))

    return render_template('gerente/nueva_materia_prima.html', title='Nueva Materia Prima', productos=productos)


@gerente_bp.route('/materias-primas/<int:mp_id>/ingreso', methods=['GET', 'POST'])
@gerente_o_admin_requerido
def ingreso_stock(mp_id):
    """Registrar un ingreso de stock para una materia prima (compra)."""
    mp = MateriaPrima.query.get_or_404(mp_id)

    if request.method == 'POST':
        cantidad_str = request.form.get('cantidad', '').strip()
        descripcion = request.form.get('descripcion', '').strip()

        try:
            cantidad = Decimal(cantidad_str)
            if cantidad <= 0:
                raise ValueError
        except (InvalidOperation, ValueError):
            flash('La cantidad debe ser un número mayor a cero.', 'danger')
            return render_template('gerente/ingreso_stock.html', title='Registrar Ingreso', mp=mp)

        stock_anterior = mp.stock_actual or Decimal('0')

        # Sumar al stock de la MP
        mp.agregar_stock(cantidad)
        stock_resultante = mp.stock_actual

        # Si esta MP está vinculada a un Producto, mantener ambos stocks exactamente idénticos
        prod_vinc = mp.get_producto_vinculado()
        if prod_vinc:
            prod_vinc.stock_actual = mp.stock_actual

        # Registrar movimiento
        movimiento = MovimientoMateriaPrima(
            materia_prima_id=mp.id,
            tipo='ingreso',
            cantidad=cantidad,
            descripcion=descripcion or f'Ingreso de stock — {mp.nombre}',
            usuario_id=current_user.id,
            stock_anterior=stock_anterior,
            stock_resultante=stock_resultante
        )
        db.session.add(movimiento)
        db.session.commit()

        flash(f'Se agregaron {cantidad} {mp.unidad} de "{mp.nombre}". '
              f'Stock actual: {mp.stock_actual} {mp.unidad}.', 'success')
        return redirect(url_for('gerente.materias_primas'))

    return render_template('gerente/ingreso_stock.html', title='Registrar Ingreso', mp=mp)


@gerente_bp.route('/materias-primas/<int:mp_id>/movimientos')
@gerente_o_admin_requerido
def movimientos_mp(mp_id):
    """Historial de movimientos de una materia prima."""
    mp = MateriaPrima.query.get_or_404(mp_id)
    movimientos = MovimientoMateriaPrima.query.filter_by(
        materia_prima_id=mp_id
    ).order_by(
        MovimientoMateriaPrima.fecha_creacion.desc(),
        MovimientoMateriaPrima.id.desc()
    ).limit(100).all()

    # Reconstrucción retrospectiva para movimientos históricos que no tengan stock guardado
    cur_stock = float(mp.stock_actual or 0)
    for mov in movimientos:
        if mov.stock_resultante is not None:
            mov.stock_momento = float(mov.stock_resultante)
            mov.stock_previo = float(mov.stock_anterior) if mov.stock_anterior is not None else None
            cur_stock = mov.stock_previo if mov.stock_previo is not None else mov.stock_momento
        else:
            cant = float(mov.cantidad or 0)
            mov.stock_momento = cur_stock
            if mov.tipo == 'ingreso':
                prev = cur_stock - cant
            elif mov.tipo in ('egreso_produccion', 'egreso'):
                prev = cur_stock + cant
            elif mov.tipo in ('ajuste', 'reajuste'):
                if '+' in (mov.descripcion or ''):
                    prev = cur_stock - cant
                else:
                    prev = cur_stock + cant
            else:
                prev = cur_stock + cant
            mov.stock_previo = prev
            cur_stock = prev

    return render_template('gerente/movimientos_mp.html',
                           title=f'Movimientos — {mp.nombre}', mp=mp, movimientos=movimientos)


@gerente_bp.route('/materias-primas/<int:mp_id>/productos')
@gerente_o_admin_requerido
def productos_por_materia_prima(mp_id):
    """
    Endpoint AJAX: Devuelve la lista de productos y fórmulas intermedias
    en las que está incluida esta materia prima como ingrediente o insumo.
    """
    mp = MateriaPrima.query.get_or_404(mp_id)

    # 1. Productos finales que usan esta MP en su formulación
    formulaciones = (
        FormulacionProducto.query
        .filter_by(materia_prima_id=mp.id)
        .join(Producto, FormulacionProducto.producto_id == Producto.id)
        .order_by(Producto.nombre)
        .all()
    )

    productos_data = []
    for f in formulaciones:
        prod = f.producto
        productos_data.append({
            'id': prod.id,
            'nombre': prod.nombre,
            'unidad': prod.unidad or 'unidad',
            'disponible': prod.disponible,
            'cantidad_por_unidad': float(f.cantidad_por_unidad),
            'grupo_alternativa': f.grupo_alternativa,
            'es_alternativa': f.grupo_alternativa is not None,
            'url_formula': url_for('gerente.editar_formula', producto_id=prod.id)
        })

    # 2. Fórmulas de otras materias primas donde esta MP es usada como componente
    formulas_mp = (
        FormulacionMateriaPrima.query
        .filter_by(componente_id=mp.id)
        .join(MateriaPrima, FormulacionMateriaPrima.materia_prima_id == MateriaPrima.id)
        .order_by(MateriaPrima.nombre)
        .all()
    )

    materias_intermedias_data = []
    for f_mp in formulas_mp:
        mp_padre = f_mp.materia_prima
        materias_intermedias_data.append({
            'id': mp_padre.id,
            'nombre': mp_padre.nombre,
            'unidad': mp_padre.unidad,
            'stock_actual': float(mp_padre.stock_actual or 0),
            'cantidad_por_unidad': float(f_mp.cantidad_por_unidad),
            'url_formula': url_for('gerente.formula_materia_prima', mp_id=mp_padre.id)
        })

    return jsonify({
        'materia_prima': {
            'id': mp.id,
            'nombre': mp.nombre,
            'unidad': mp.unidad,
            'stock_actual': float(mp.stock_actual or 0),
        },
        'productos': productos_data,
        'materias_intermedias': materias_intermedias_data
    })


@gerente_bp.route('/materias-primas/<int:mp_id>/reajuste-stock', methods=['POST'])
@gerente_o_admin_requerido
def reajuste_stock_mp(mp_id):
    """
    Registra un reajuste formal de stock de una materia prima.
    Requiere el stock contado, una descripción del problema y un motivo obligatorios.
    Si la MP tiene un Producto vinculado, sincroniza su stock también.
    """
    mp = MateriaPrima.query.get_or_404(mp_id)
    nuevo_stock_str = request.form.get('nuevo_stock', '').strip()
    descripcion_problema = request.form.get('descripcion_problema', '').strip()
    motivo_reajuste = request.form.get('motivo_reajuste', '').strip()

    # Validar stock
    try:
        nuevo_stock = Decimal(nuevo_stock_str)
        if nuevo_stock < 0:
            raise ValueError
    except (InvalidOperation, ValueError):
        flash('El stock debe ser un número válido mayor o igual a cero.', 'danger')
        return redirect(url_for('gerente.movimientos_mp', mp_id=mp_id))

    # Validar campos obligatorios
    if not descripcion_problema:
        flash('La descripción del problema es obligatoria para registrar un reajuste.', 'danger')
        return redirect(url_for('gerente.movimientos_mp', mp_id=mp_id))
    if not motivo_reajuste:
        flash('El motivo del reajuste es obligatorio.', 'danger')
        return redirect(url_for('gerente.movimientos_mp', mp_id=mp_id))

    stock_anterior = mp.stock_actual or Decimal('0')
    diferencia = nuevo_stock - stock_anterior
    signo = '+' if diferencia >= 0 else ''

    descripcion_movimiento = (
        f"[REAJUSTE] Problema: {descripcion_problema} | "
        f"Motivo: {motivo_reajuste} | "
        f"Diferencia: {signo}{float(diferencia):.3f} {mp.unidad}"
    )

    # Actualizar stock de la MP
    mp.stock_actual = nuevo_stock

    # Sincronizar Producto vinculado si existe
    prod_vinc = mp.get_producto_vinculado()
    if prod_vinc:
        prod_vinc.stock_actual = nuevo_stock

    # Registrar movimiento
    movimiento = MovimientoMateriaPrima(
        materia_prima_id=mp.id,
        tipo='reajuste',
        cantidad=abs(diferencia) if diferencia != 0 else nuevo_stock,
        descripcion=descripcion_movimiento,
        usuario_id=current_user.id,
        stock_anterior=stock_anterior,
        stock_resultante=nuevo_stock
    )
    db.session.add(movimiento)
    db.session.commit()

    flash(
        f'Reajuste de "{mp.nombre}" registrado: '
        f'{float(stock_anterior):.3f} → {float(nuevo_stock):.3f} {mp.unidad}.',
        'success'
    )
    return redirect(url_for('gerente.movimientos_mp', mp_id=mp_id))


@gerente_bp.route('/materias-primas/<int:mp_id>/editar', methods=['GET', 'POST'])
@gerente_o_admin_requerido
def editar_materia_prima(mp_id):
    """Editar nombre, descripción, unidad, stock mínimo y producto vinculado de una materia prima."""
    mp = MateriaPrima.query.get_or_404(mp_id)
    productos = Producto.query.filter_by(disponible=True).order_by(Producto.nombre).all()

    if request.method == 'POST':
        nombre = request.form.get('nombre', '').strip()
        descripcion = request.form.get('descripcion', '').strip()
        unidad = request.form.get('unidad', '').strip()
        stock_minimo_str = request.form.get('stock_minimo', '0').strip()
        producto_id = request.form.get('producto_id', type=int) or None

        if not nombre or not unidad:
            flash('El nombre y la unidad son obligatorios.', 'danger')
            return render_template('gerente/editar_materia_prima.html',
                                   title=f'Editar — {mp.nombre}', mp=mp, productos=productos)

        # Verificar que el nuevo nombre no lo use otra MP distinta
        duplicada = MateriaPrima.query.filter(
            MateriaPrima.nombre == nombre,
            MateriaPrima.id != mp_id
        ).first()
        if duplicada:
            flash(f'Ya existe otra materia prima con el nombre "{nombre}".', 'danger')
            return render_template('gerente/editar_materia_prima.html',
                                   title=f'Editar — {mp.nombre}', mp=mp, productos=productos)

        try:
            stock_minimo = Decimal(stock_minimo_str) if stock_minimo_str else Decimal('0')
        except InvalidOperation:
            flash('El stock mínimo debe ser un número válido.', 'danger')
            return render_template('gerente/editar_materia_prima.html',
                                   title=f'Editar — {mp.nombre}', mp=mp, productos=productos)

        nombre_anterior = mp.nombre
        mp.nombre = nombre
        mp.descripcion = descripcion or None
        mp.unidad = unidad
        mp.stock_minimo = stock_minimo
        mp.producto_id = producto_id
        db.session.commit()

        if nombre != nombre_anterior:
            flash(f'Materia prima renombrada de "{nombre_anterior}" a "{nombre}". '
                  f'Se actualizó en todas las fórmulas automáticamente.', 'success')
        else:
            flash(f'Materia prima "{nombre}" actualizada correctamente.', 'success')

        return redirect(url_for('gerente.materias_primas'))

    return render_template('gerente/editar_materia_prima.html',
                           title=f'Editar — {mp.nombre}', mp=mp, productos=productos)


@gerente_bp.route('/materias-primas/<int:mp_id>/formula-propia', methods=['GET', 'POST'])
@gerente_o_admin_requerido
def formula_materia_prima(mp_id):
    """
    Gestiona la fórmula propia de una Materia Prima.
    Permite definir que una MP se produce internamente a partir de otras MPs.
    El cálculo de cantidad es igual al de productos:
        cantidad_por_unidad = cantidad_en_lote / lote_base
    """
    mp = MateriaPrima.query.get_or_404(mp_id)

    # Todas las MPs disponibles EXCEPTO la propia (no puede ser componente de sí misma)
    mps_disponibles = MateriaPrima.query.filter(
        MateriaPrima.activo == True,
        MateriaPrima.id != mp_id
    ).order_by(MateriaPrima.nombre).all()

    componentes_actuales = FormulacionMateriaPrima.query.filter_by(
        materia_prima_id=mp_id
    ).order_by(FormulacionMateriaPrima.id).all()

    if request.method == 'POST':
        accion = request.form.get('accion')

        # ── Agregar componente ──
        if accion == 'agregar':
            comp_id_str = request.form.get('componente_id', '').strip()
            lote_base_str = request.form.get('lote_base', '').strip()
            cantidad_lote_str = request.form.get('cantidad_lote', '').strip()

            try:
                comp_id = int(comp_id_str)
                lote_base = Decimal(lote_base_str)
                cantidad_lote = Decimal(cantidad_lote_str)
                if lote_base <= 0 or cantidad_lote <= 0:
                    raise ValueError
            except (ValueError, InvalidOperation):
                flash('Verificá que el lote base, el componente y la cantidad sean válidos.', 'danger')
                return redirect(url_for('gerente.formula_materia_prima', mp_id=mp_id))

            # Evitar que se agregue a sí misma como componente
            if comp_id == mp_id:
                flash('Una materia prima no puede ser componente de sí misma.', 'danger')
                return redirect(url_for('gerente.formula_materia_prima', mp_id=mp_id))

            componente = MateriaPrima.query.get(comp_id)
            if not componente:
                flash('Componente no encontrado.', 'danger')
                return redirect(url_for('gerente.formula_materia_prima', mp_id=mp_id))

            cantidad_por_unidad = cantidad_lote / lote_base

            existente = FormulacionMateriaPrima.query.filter_by(
                materia_prima_id=mp_id, componente_id=comp_id
            ).first()

            if existente:
                existente.cantidad_por_unidad = cantidad_por_unidad
                flash(f'Se actualizó "{componente.nombre}" en la fórmula.', 'success')
            else:
                nuevo = FormulacionMateriaPrima(
                    materia_prima_id=mp_id,
                    componente_id=comp_id,
                    cantidad_por_unidad=cantidad_por_unidad
                )
                db.session.add(nuevo)
                flash(f'"{componente.nombre}" agregado como componente '
                      f'({cantidad_lote} {componente.unidad} / {lote_base} → '
                      f'{float(cantidad_por_unidad):.4f}/unidad).', 'success')

            db.session.commit()
            return redirect(url_for('gerente.formula_materia_prima', mp_id=mp_id))

        # ── Eliminar componente ──
        elif accion == 'eliminar':
            comp_formula_id = request.form.get('comp_formula_id')
            comp_formula = FormulacionMateriaPrima.query.get(comp_formula_id)
            if comp_formula and comp_formula.materia_prima_id == mp_id:
                nombre_comp = comp_formula.componente.nombre
                db.session.delete(comp_formula)
                db.session.commit()
                flash(f'Se eliminó "{nombre_comp}" de la fórmula.', 'info')
            return redirect(url_for('gerente.formula_materia_prima', mp_id=mp_id))

    return render_template(
        'gerente/formula_materia_prima.html',
        title=f'Fórmula propia — {mp.nombre}',
        mp=mp,
        componentes=componentes_actuales,
        mps_disponibles=mps_disponibles
    )


# ─────────────────────────────────────────────
# FÓRMULAS DE PRODUCTOS
# ─────────────────────────────────────────────

@gerente_bp.route('/productos/formulas')
@gerente_requerido
def formulas():
    """Lista de productos con indicador de si tienen fórmula cargada."""
    productos = Producto.query.filter_by(disponible=True).order_by(Producto.nombre).all()
    return render_template('gerente/formulas.html', title='Fórmulas de Productos', productos=productos)


@gerente_bp.route('/productos/<int:producto_id>/formula', methods=['GET', 'POST'])
@gerente_requerido
def editar_formula(producto_id):
    """
    Editar la fórmula de un producto.
    El gerente ingresa:
        - Lote base: para cuántos litros/unidades es la fórmula
        - Cantidad de cada materia prima usada en ese lote
    El sistema calcula y guarda cantidad_por_unidad = cantidad / lote_base.
    """
    producto = Producto.query.get_or_404(producto_id)
    mps_disponibles = MateriaPrima.query.filter_by(activo=True).order_by(MateriaPrima.nombre).all()
    formulaciones_actuales = FormulacionProducto.query.filter_by(
        producto_id=producto_id
    ).order_by(FormulacionProducto.grupo_alternativa.nullslast(), FormulacionProducto.id).all()

    if request.method == 'POST':
        accion = request.form.get('accion')

        # ── Agregar ingrediente (normal o variante) ──
        if accion == 'agregar':
            mp_id_str = request.form.get('materia_prima_id', '').strip()
            lote_base_str = request.form.get('lote_base', '').strip()
            cantidad_lote_str = request.form.get('cantidad_lote', '').strip()
            # ID del ingrediente al que queremos agregar como variante (opcional)
            variante_de_id_str = request.form.get('variante_de_id', '').strip()

            try:
                mp_id = int(mp_id_str)
                lote_base = Decimal(lote_base_str)
                cantidad_lote = Decimal(cantidad_lote_str)
                if lote_base <= 0 or cantidad_lote <= 0:
                    raise ValueError
            except (ValueError, InvalidOperation):
                flash('Verificá que el lote base, la materia prima y la cantidad sean válidos.', 'danger')
                return redirect(url_for('gerente.editar_formula', producto_id=producto_id))

            mp = MateriaPrima.query.get(mp_id)
            if not mp:
                flash('Materia prima no encontrada.', 'danger')
                return redirect(url_for('gerente.editar_formula', producto_id=producto_id))

            cantidad_por_unidad = cantidad_lote / lote_base

            # Verificar si ya existe esa MP en la fórmula
            existente = FormulacionProducto.query.filter_by(
                producto_id=producto_id, materia_prima_id=mp_id
            ).first()

            if existente:
                existente.cantidad_por_unidad = cantidad_por_unidad
                flash(f'Se actualizó "{mp.nombre}" en la fórmula.', 'success')
                db.session.commit()
                return redirect(url_for('gerente.editar_formula', producto_id=producto_id))

            # Determinar grupo_alternativa
            grupo = None
            if variante_de_id_str:
                try:
                    variante_de_id = int(variante_de_id_str)
                    origen = FormulacionProducto.query.get(variante_de_id)
                    if origen and origen.producto_id == producto_id:
                        if origen.grupo_alternativa:
                            # El origen ya tiene grupo → usar el mismo
                            grupo = origen.grupo_alternativa
                        else:
                            # El origen no tiene grupo → crear uno nuevo y asignarlo al origen también
                            max_grupo = db.session.query(
                                db.func.max(FormulacionProducto.grupo_alternativa)
                            ).filter_by(producto_id=producto_id).scalar() or 0
                            grupo = max_grupo + 1
                            origen.grupo_alternativa = grupo
                except (ValueError, TypeError):
                    pass

            nueva = FormulacionProducto(
                producto_id=producto_id,
                materia_prima_id=mp_id,
                cantidad_por_unidad=cantidad_por_unidad,
                grupo_alternativa=grupo
            )
            db.session.add(nueva)
            db.session.commit()

            if grupo:
                flash(f'"{mp.nombre}" agregada como variante del grupo {grupo}.', 'success')
            else:
                flash(f'"{mp.nombre}" agregada a la fórmula '
                      f'({cantidad_lote} {mp.unidad} / {lote_base} → '
                      f'{float(cantidad_por_unidad):.4f}/unidad).', 'success')

            return redirect(url_for('gerente.editar_formula', producto_id=producto_id))

        # ── Eliminar una línea de la fórmula ──
        elif accion == 'eliminar':
            formulacion_id = request.form.get('formulacion_id')
            formulacion = FormulacionProducto.query.get(formulacion_id)
            if formulacion and formulacion.producto_id == producto_id:
                nombre_mp = formulacion.materia_prima.nombre
                grupo_era = formulacion.grupo_alternativa

                db.session.delete(formulacion)
                db.session.flush()

                # Si al eliminar queda solo una MP en ese grupo, quitar el grupo (ya no hay alternativa)
                if grupo_era is not None:
                    restantes = FormulacionProducto.query.filter_by(
                        producto_id=producto_id, grupo_alternativa=grupo_era
                    ).count()
                    if restantes == 1:
                        unico = FormulacionProducto.query.filter_by(
                            producto_id=producto_id, grupo_alternativa=grupo_era
                        ).first()
                        if unico:
                            unico.grupo_alternativa = None

                db.session.commit()
                flash(f'Se eliminó "{nombre_mp}" de la fórmula.', 'info')
            return redirect(url_for('gerente.editar_formula', producto_id=producto_id))

    # Organizar formulaciones para el template: agrupar por grupo_alternativa
    grupos = {}    # grupo_num → [FormulacionProducto, ...]
    sin_grupo = [] # ingredientes sin variantes

    for f in formulaciones_actuales:
        if f.grupo_alternativa is not None:
            grupos.setdefault(f.grupo_alternativa, []).append(f)
        else:
            sin_grupo.append(f)

    return render_template(
        'gerente/editar_formula.html',
        title=f'Fórmula — {producto.nombre}',
        producto=producto,
        formulaciones=formulaciones_actuales,
        sin_grupo=sin_grupo,
        grupos=grupos,
        mps_disponibles=mps_disponibles
    )


# ─────────────────────────────────────────────
# STOCK DE PRODUCTOS E HISTORIAL DE PRODUCCIÓN
# ─────────────────────────────────────────────

@gerente_bp.route('/stock')
@gerente_requerido
def stock():
    """
    Vista detallada y completa del stock de productos para Gerencia.
    Incluye resumen estadístico, buscador dinámico en tiempo real
    y métricas acumuladas e históricas de producción por producto.
    """
    productos = Producto.query.filter_by(disponible=True).order_by(Producto.nombre).all()

    # Rango de la semana actual (Lunes a Viernes)
    today = date.today()
    monday = today - timedelta(days=today.weekday())
    friday = monday + timedelta(days=4)

    # Producción semanal por producto
    producciones_semanales = db.session.query(
        ProduccionDiaria.producto_id,
        func.sum(ProduccionDiaria.cantidad).label('total_semanal'),
        func.count(ProduccionDiaria.id).label('lotes_semanales')
    ).filter(
        ProduccionDiaria.fecha_produccion >= monday,
        ProduccionDiaria.fecha_produccion <= friday
    ).group_by(ProduccionDiaria.producto_id).all()

    semanales_dict = {r.producto_id: {'total': float(r.total_semanal or 0), 'lotes': r.lotes_semanales} for r in producciones_semanales}

    # Producción histórica acumulada por producto
    producciones_historicas = db.session.query(
        ProduccionDiaria.producto_id,
        func.sum(ProduccionDiaria.cantidad).label('total_historico'),
        func.count(ProduccionDiaria.id).label('lotes_historicos')
    ).group_by(ProduccionDiaria.producto_id).all()

    historico_dict = {r.producto_id: {'total': float(r.total_historico or 0), 'lotes': r.lotes_historicos} for r in producciones_historicas}

    # Construir objeto enriquecido para cada producto
    productos_detalle = []
    total_lotes_global = 0
    total_volumen_global = 0.0

    for p in productos:
        h_info = historico_dict.get(p.id, {'total': 0.0, 'lotes': 0})
        s_info = semanales_dict.get(p.id, {'total': 0.0, 'lotes': 0})

        # Si el producto tiene una MP vinculada, tomar el stock real de la MP
        mp_vinc = p.get_materia_prima_vinculada()
        if mp_vinc:
            stock_val = float(mp_vinc.stock_actual or 0)
            if p.stock_actual != mp_vinc.stock_actual:
                p.stock_actual = mp_vinc.stock_actual
        else:
            stock_val = float(p.stock_actual or 0)

        # Última producción registrada
        ultima_prod = ProduccionDiaria.query.filter_by(producto_id=p.id).order_by(ProduccionDiaria.fecha_creacion.desc()).first()

        total_lotes_global += h_info['lotes']
        total_volumen_global += h_info['total']

        productos_detalle.append({
            'producto': p,
            'stock_actual': stock_val,
            'semanal_total': s_info['total'],
            'semanal_lotes': s_info['lotes'],
            'historico_total': h_info['total'],
            'historico_lotes': h_info['lotes'],
            'ultima_produccion': ultima_prod
        })

    # Estadísticas generales para las tarjetas del encabezado
    total_productos = len(productos)
    productos_con_stock = sum(1 for item in productos_detalle if item['stock_actual'] > 0)

    return render_template(
        'gerente/stock.html',
        title='Stock e Historial de Productos',
        productos_detalle=productos_detalle,
        total_productos=total_productos,
        productos_con_stock=productos_con_stock,
        total_lotes_global=total_lotes_global,
        total_volumen_global=total_volumen_global
    )


@gerente_bp.route('/stock/producto/<int:producto_id>/historial')
@gerente_requerido
def historial_producto(producto_id):
    """
    Endpoint AJAX: devuelve el historial completo de producciones de un producto,
    incluyendo detalles del lote, fecha, operario y materias primas descontadas.
    """
    producto = Producto.query.get_or_404(producto_id)
    mp_vinc = producto.get_materia_prima_vinculada()
    stock_actual_val = float(mp_vinc.stock_actual if mp_vinc else (producto.stock_actual or 0))

    producciones = ProduccionDiaria.query.filter_by(
        producto_id=producto_id
    ).order_by(ProduccionDiaria.fecha_creacion.desc()).all()

    historial = []
    for prod in producciones:
        # Obtener movimientos de materia prima asociados a esta producción
        movimientos = MovimientoMateriaPrima.query.filter_by(
            produccion_id=prod.id,
            tipo='egreso_produccion'
        ).all()

        materias_descontadas = []
        for m in movimientos:
            materias_descontadas.append({
                'nombre': m.materia_prima.nombre if m.materia_prima else 'Desconocida',
                'cantidad': float(m.cantidad or 0),
                'unidad': m.materia_prima.unidad if m.materia_prima else ''
            })

        historial.append({
            'id': prod.id,
            'cantidad': float(prod.cantidad or 0),
            'unidad': prod.unidad,
            'fecha_produccion': prod.fecha_produccion.strftime('%d/%m/%Y') if prod.fecha_produccion else '—',
            'fecha_creacion': prod.fecha_creacion.strftime('%d/%m/%Y %H:%M') if prod.fecha_creacion else '—',
            'usuario_nombre': prod.usuario.nombre if prod.usuario else 'Sistema',
            'observaciones': prod.observaciones or '',
            'materias_descontadas': materias_descontadas
        })

    return jsonify({
        'producto': {
            'id': producto.id,
            'nombre': producto.nombre,
            'unidad': producto.unidad or '',
            'stock_actual': stock_actual_val,
            'total_lotes': len(producciones)
        },
        'historial': historial
    })


@gerente_bp.route('/stock/producto/<int:producto_id>/movimientos')
@gerente_requerido
def movimientos_producto_gerente(producto_id):
    from app.routes.administracion import movimientos_producto
    return movimientos_producto(producto_id)



@gerente_bp.route('/stock/producto/<int:producto_id>/editar-stock', methods=['POST'])
@gerente_requerido
def editar_stock_producto(producto_id):
    """
    Permite al Gerente corregir o editar directamente el stock actual de un producto.
    Si el producto tiene una materia prima vinculada, sincroniza su stock y genera un movimiento de ajuste.
    """
    producto = Producto.query.get_or_404(producto_id)
    nuevo_stock_str = request.form.get('nuevo_stock', '').strip()
    motivo = request.form.get('motivo', '').strip()

    try:
        nuevo_stock = Decimal(nuevo_stock_str)
        if nuevo_stock < 0:
            raise ValueError
    except (InvalidOperation, ValueError):
        flash('El stock debe ser un número válido mayor o igual a cero.', 'danger')
        return redirect(url_for('gerente.stock'))

    stock_anterior = producto.stock_actual or Decimal('0')
    diferencia = nuevo_stock - stock_anterior

    producto.stock_actual = nuevo_stock

    # Sincronizar MP vinculada si existe
    mp_vinc = producto.get_materia_prima_vinculada()
    if mp_vinc:
        stock_ant_mp = mp_vinc.stock_actual or Decimal('0')
        mp_vinc.stock_actual = nuevo_stock
        if diferencia != 0:
            movimiento = MovimientoMateriaPrima(
                materia_prima_id=mp_vinc.id,
                tipo='ajuste',
                cantidad=abs(diferencia),
                descripcion=motivo or f"Ajuste manual de stock ({'+' if diferencia > 0 else '-'}{abs(diferencia)} {producto.unidad or ''})",
                usuario_id=current_user.id,
                stock_anterior=stock_ant_mp,
                stock_resultante=nuevo_stock
            )
            db.session.add(movimiento)

    db.session.commit()
    flash(f'Stock de "{producto.nombre}" actualizado correctamente a {nuevo_stock} {producto.unidad or ""}.', 'success')
    return redirect(url_for('gerente.stock'))


@gerente_bp.route('/stock/producto/<int:producto_id>/reajuste-stock', methods=['POST'])
@gerente_o_admin_requerido
def reajuste_stock_producto(producto_id):
    """
    Permite al Gerente o Administración registrar un reajuste formal de stock.
    A diferencia del ajuste manual, este registro exige una descripción del problema
    y un motivo del reajuste, y queda registrado como tipo 'reajuste' en los movimientos.
    """
    producto = Producto.query.get_or_404(producto_id)
    nuevo_stock_str = request.form.get('nuevo_stock', '').strip()
    descripcion_problema = request.form.get('descripcion_problema', '').strip()
    motivo_reajuste = request.form.get('motivo_reajuste', '').strip()

    # Validar stock
    try:
        nuevo_stock = Decimal(nuevo_stock_str)
        if nuevo_stock < 0:
            raise ValueError
    except (InvalidOperation, ValueError):
        flash('El stock debe ser un número válido mayor o igual a cero.', 'danger')
        return redirect(url_for('gerente.stock'))

    # Validar campos obligatorios
    if not descripcion_problema:
        flash('La descripción del problema es obligatoria para registrar un reajuste.', 'danger')
        return redirect(url_for('gerente.stock'))
    if not motivo_reajuste:
        flash('El motivo del reajuste es obligatorio.', 'danger')
        return redirect(url_for('gerente.stock'))

    stock_anterior = producto.stock_actual or Decimal('0')
    diferencia = nuevo_stock - stock_anterior
    signo = '+' if diferencia >= 0 else ''

    # Descripción completa del movimiento
    descripcion_movimiento = (
        f"[REAJUSTE] Problema: {descripcion_problema} | "
        f"Motivo: {motivo_reajuste} | "
        f"Diferencia: {signo}{float(diferencia):.2f} {producto.unidad or ''}"
    )

    # Actualizar stock del producto
    producto.stock_actual = nuevo_stock

    # Sincronizar MP vinculada y registrar movimiento
    mp_vinc = producto.get_materia_prima_vinculada()
    if mp_vinc:
        stock_ant_mp = mp_vinc.stock_actual or Decimal('0')
        mp_vinc.stock_actual = nuevo_stock
        movimiento = MovimientoMateriaPrima(
            materia_prima_id=mp_vinc.id,
            tipo='reajuste',
            cantidad=abs(diferencia) if diferencia != 0 else nuevo_stock,
            descripcion=descripcion_movimiento,
            usuario_id=current_user.id,
            stock_anterior=stock_ant_mp,
            stock_resultante=nuevo_stock
        )
        db.session.add(movimiento)

    db.session.commit()
    flash(
        f'Reajuste de stock de "{producto.nombre}" registrado: '
        f'{float(stock_anterior):.2f} → {float(nuevo_stock):.2f} {producto.unidad or ""}.',
        'success'
    )
    return redirect(url_for('gerente.stock'))

# ─────────────────────────────────────────────
# HISTORIAL DE BILLETERA DE REPARTIDORES
# ─────────────────────────────────────────────

@gerente_bp.route('/repartidores/billetera')
@gerente_requerido
def historial_repartidores():
    """
    Panel exclusivo de Gerencia para consultar cuánto tenía cada repartidor
    en su billetera al momento de cerrar ruta, filtrado por fecha.

    Filtros disponibles (parámetros GET):
        - fecha_desde : date  (default: últimos 30 días)
        - fecha_hasta : date  (default: hoy)
        - repartidor_id : int (default: todos)
    """
    OFFSET_ARG = timedelta(hours=3)
    hoy = (datetime.utcnow() - OFFSET_ARG).date()
    hace_30 = hoy - timedelta(days=30)

    # ── Leer filtros ──
    fecha_desde_str = request.args.get('fecha_desde', '')
    fecha_hasta_str = request.args.get('fecha_hasta', '')
    repartidor_id_str = request.args.get('repartidor_id', '')

    try:
        fecha_desde = datetime.strptime(fecha_desde_str, '%Y-%m-%d').date() if fecha_desde_str else hace_30
    except ValueError:
        fecha_desde = hace_30

    try:
        fecha_hasta = datetime.strptime(fecha_hasta_str, '%Y-%m-%d').date() if fecha_hasta_str else hoy
    except ValueError:
        fecha_hasta = hoy

    repartidor_id = int(repartidor_id_str) if repartidor_id_str.isdigit() else None

    # ── Consulta principal ──
    # Convertir rango del día en hora Argentina (00:00:00 a 23:59:59.999999) a UTC (+3h)
    desde_utc = datetime(fecha_desde.year, fecha_desde.month, fecha_desde.day, 0, 0, 0) + OFFSET_ARG
    hasta_utc = datetime(fecha_hasta.year, fecha_hasta.month, fecha_hasta.day, 23, 59, 59, 999999) + OFFSET_ARG

    query = CierreRuta.query.filter(
        CierreRuta.fecha_cierre >= desde_utc,
        CierreRuta.fecha_cierre <= hasta_utc
    )

    if repartidor_id:
        query = query.filter(CierreRuta.repartidor_id == repartidor_id)

    cierres = query.order_by(CierreRuta.fecha_cierre.desc()).all()

    # ── Totales consolidados por lote_cierre (para rutas cerradas en conjunto) ──
    totales_por_lote = {}
    for c in cierres:
        if c.lote_cierre:
            if c.lote_cierre not in totales_por_lote:
                totales_por_lote[c.lote_cierre] = {
                    'total_efectivo': 0.0,
                    'total_transferencia': 0.0,
                    'total_cheque': 0.0,
                    'total_gastos': 0.0,
                    'neto_efectivo': 0.0,
                    'count': 0
                }
            totales_por_lote[c.lote_cierre]['total_efectivo'] += float(c.total_efectivo)
            totales_por_lote[c.lote_cierre]['total_transferencia'] += float(c.total_transferencia)
            totales_por_lote[c.lote_cierre]['total_cheque'] += float(c.total_cheque)
            totales_por_lote[c.lote_cierre]['total_gastos'] += float(c.total_gastos)
            totales_por_lote[c.lote_cierre]['neto_efectivo'] += float(c.neto_efectivo)
            totales_por_lote[c.lote_cierre]['count'] += 1

    # ── Totales del período ──
    total_efectivo_periodo      = sum(float(c.total_efectivo)      for c in cierres)
    total_transferencia_periodo = sum(float(c.total_transferencia)  for c in cierres)
    total_cheque_periodo        = sum(float(c.total_cheque)         for c in cierres)
    total_gastos_periodo        = sum(float(c.total_gastos)         for c in cierres)
    total_neto_periodo          = sum(float(c.neto_efectivo)        for c in cierres)
    cantidad_cierres            = len(cierres)

    # ── Lista de repartidores para el filtro ──
    repartidores = Usuario.query.filter_by(rol='repartidor', activo=True).order_by(Usuario.nombre).all()

    return render_template(
        'gerente/historial_repartidores.html',
        title='Historial de Billetera — Repartidores',
        cierres=cierres,
        repartidores=repartidores,
        totales_por_lote=totales_por_lote,
        # Filtros aplicados
        fecha_desde=fecha_desde,
        fecha_hasta=fecha_hasta,
        repartidor_id_filtro=repartidor_id,
        # Totales del período
        total_efectivo_periodo=total_efectivo_periodo,
        total_transferencia_periodo=total_transferencia_periodo,
        total_cheque_periodo=total_cheque_periodo,
        total_gastos_periodo=total_gastos_periodo,
        total_neto_periodo=total_neto_periodo,
        cantidad_cierres=cantidad_cierres,
        hoy=hoy,
        timedelta=timedelta,
    )


@gerente_bp.route('/cierres-ruta/<int:cierre_id>/detalle')
@gerente_o_admin_requerido
def detalle_cierre_ruta(cierre_id):
    """
    Endpoint AJAX: devuelve el desglose completo de cobros y gastos vinculados
    a un CierreRuta, indicando a qué corresponde cada cobro (boleta del día,
    cuenta corriente, cheques con fecha) y el motivo/concepto de cada gasto.
    """
    from app.models.cliente import Cliente

    cierre = CierreRuta.query.get_or_404(cierre_id)
    OFFSET_ARG = timedelta(hours=3)
    fecha_arg = cierre.fecha_cierre - OFFSET_ARG

    # Cobros vinculados directamente al cierre
    pagos = cierre.pagos.order_by(PagoBoleta.fecha_cobro.asc()).all()

    # Si es un cierre histórico previo a la vinculación y no tiene pagos enlazados
    if not pagos and cierre.cantidad_cobros > 0:
        clientes_ruta_ids = [cl.id for cl in Cliente.query.filter_by(ruta=cierre.ruta).all()]
        q_pagos = PagoBoleta.query.filter(
            PagoBoleta.cobrado_por_id == cierre.repartidor_id,
            PagoBoleta.procesado == True,
            (PagoBoleta.cierre_ruta_id == None) | (PagoBoleta.cierre_ruta_id == cierre.id),
            PagoBoleta.fecha_cobro <= cierre.fecha_cierre
        )
        if clientes_ruta_ids:
            pagos_cand = q_pagos.filter(PagoBoleta.cliente_id.in_(clientes_ruta_ids)).order_by(PagoBoleta.fecha_cobro.desc()).limit(cierre.cantidad_cobros).all()
        else:
            pagos_cand = []
        if not pagos_cand:
            pagos_cand = q_pagos.order_by(PagoBoleta.fecha_cobro.desc()).limit(cierre.cantidad_cobros).all()
        pagos = list(reversed(pagos_cand))

    pagos_data = []
    for p in pagos:
        fecha_pago_arg = p.fecha_cobro - OFFSET_ARG if p.fecha_cobro else None
        aplicado_boleta = float(p.aplicado_boleta or 0)
        aplicado_cc = float(p.aplicado_cc or 0)
        saldo_favor = float(p.saldo_favor or 0)
        total_recibido = float(p.total_recibido or 0)

        # Conceptos legibles de imputación
        conceptos = []
        if aplicado_boleta > 0:
            if p.boleta_id:
                conceptos.append(f"Boleta #{p.boleta_id} (${aplicado_boleta:,.2f})")
            else:
                conceptos.append(f"Boleta del día (${aplicado_boleta:,.2f})")
        if aplicado_cc > 0:
            conceptos.append(f"Cuenta Corriente / Deuda anterior (${aplicado_cc:,.2f})")
        if saldo_favor > 0:
            conceptos.append(f"Saldo a favor (${saldo_favor:,.2f})")

        concepto_str = " + ".join(conceptos) if conceptos else "Cobro general"
        if total_recibido == 0 and p.notas == 'Todo a cuenta corriente':
            concepto_str = "Todo a Cuenta Corriente (no cobrado)"

        pagos_data.append({
            'id': p.id,
            'cliente': p.cliente.nombre if p.cliente else f'Cliente #{p.cliente_id}',
            'cliente_id': p.cliente_id,
            'cliente_direccion': p.cliente.direccion if p.cliente and p.cliente.direccion else '',
            'fecha_cobro': fecha_pago_arg.strftime('%d/%m/%Y %H:%M') if fecha_pago_arg else '—',
            'efectivo': float(p.efectivo),
            'transferencia': float(p.transferencia),
            'cheque': float(p.cheque),
            'fecha_cheque': p.fecha_cobro_cheque.strftime('%d/%m/%Y') if p.fecha_cobro_cheque else None,
            'total': total_recibido,
            'aplicado_boleta': aplicado_boleta,
            'aplicado_cc': aplicado_cc,
            'saldo_favor': saldo_favor,
            'concepto': concepto_str,
            'boleta_id': p.boleta_id,
            'boleta_detalle': p.boleta.descripcion if p.boleta and p.boleta.descripcion else '',
            'notas': p.notas or '',
        })

    # Gastos vinculados directamente al cierre
    gastos = cierre.gastos.order_by(GastoRepartidor.fecha_creacion.asc()).all()

    # Si es un cierre histórico previo a la vinculación y no tiene gastos enlazados
    if not gastos and cierre.cantidad_gastos > 0:
        gastos_cand = GastoRepartidor.query.filter(
            GastoRepartidor.repartidor_id == cierre.repartidor_id,
            GastoRepartidor.procesado == True,
            (GastoRepartidor.cierre_ruta_id == None) | (GastoRepartidor.cierre_ruta_id == cierre.id),
            (GastoRepartidor.fecha_creacion <= cierre.fecha_cierre) | (GastoRepartidor.fecha_creacion == None)
        ).order_by(GastoRepartidor.id.desc()).limit(cierre.cantidad_gastos).all()
        gastos = list(reversed(gastos_cand))

    gastos_data = []
    for g in gastos:
        fecha_gasto_arg = g.fecha_creacion - OFFSET_ARG if g.fecha_creacion else None
        fecha_display = fecha_gasto_arg.strftime('%d/%m/%Y %H:%M') if fecha_gasto_arg else (g.fecha.strftime('%d/%m/%Y') if g.fecha else '—')
        gastos_data.append({
            'id': g.id,
            'tipo': g.tipo,
            'monto': float(g.monto),
            'concepto': g.notas or f'Gasto de {g.tipo}',
            'notas': g.notas or '',
            'ruta': g.ruta or cierre.ruta,
            'fecha': fecha_display,
        })

    totales_lote = None
    if cierre.lote_cierre:
        cierres_lote = CierreRuta.query.filter_by(lote_cierre=cierre.lote_cierre).all()
        if len(cierres_lote) > 1:
            totales_lote = {
                'cantidad_repartidores': len(cierres_lote),
                'total_efectivo': sum(float(c.total_efectivo) for c in cierres_lote),
                'total_transferencia': sum(float(c.total_transferencia) for c in cierres_lote),
                'total_cheque': sum(float(c.total_cheque) for c in cierres_lote),
                'total_gastos': sum(float(c.total_gastos) for c in cierres_lote),
                'total_neto': sum(float(c.neto_efectivo) for c in cierres_lote),
            }

    return jsonify({
        'cierre': {
            'id': cierre.id,
            'ruta': cierre.ruta,
            'tipo_cierre': cierre.tipo_cierre,
            'repartidor': cierre.repartidor.nombre if cierre.repartidor else '—',
            'cerrado_por': cierre.cerrado_por.nombre if cierre.cerrado_por else '—',
            'fecha': fecha_arg.strftime('%d/%m/%Y %H:%M'),
            'total_efectivo': float(cierre.total_efectivo),
            'total_transferencia': float(cierre.total_transferencia),
            'total_cheque': float(cierre.total_cheque),
            'total_gastos': float(cierre.total_gastos),
            'neto_efectivo': float(cierre.neto_efectivo),
            'cantidad_cobros': cierre.cantidad_cobros,
            'cantidad_gastos': cierre.cantidad_gastos,
        },
        'pagos': pagos_data,
        'gastos': gastos_data,
        'totales_lote': totales_lote,
    })


# ─────────────────────────────────────────────
# TABLERO FINANCIERO Y DE GANANCIAS
# ─────────────────────────────────────────────

SUCURSALES_API_URL = os.environ.get('SUCURSALES_API_URL', 'https://gestion-sucursales.up.railway.app')
EMPLEADOS_API_URL = os.environ.get('EMPLEADOS_API_URL', 'https://gestion-empleados.up.railway.app')
FINANZAS_API_KEY = os.environ.get('FINANZAS_API_KEY', 'mundolimp-finanzas-secret-2026')


def _obtener_datos_sucursales(fecha_desde, fecha_hasta):
    """Consulta la API de Gestión Sucursales para el rango de fechas."""
    params = urllib.parse.urlencode({
        'desde': fecha_desde.strftime('%Y-%m-%d'),
        'hasta': fecha_hasta.strftime('%Y-%m-%d')
    })
    url = f"{SUCURSALES_API_URL.rstrip('/')}/api/finanzas/resumen?{params}"
    req = urllib.request.Request(url, headers={'X-Api-Key': FINANZAS_API_KEY})
    try:
        with urllib.request.urlopen(req, timeout=3.5) as resp:
            if resp.status == 200:
                data = json.loads(resp.read().decode('utf-8'))
                return data, True, None
            return None, False, f"Respuesta inesperada ({resp.status})"
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None, False, "API de Sucursales aún no implementada o ruta inexistente (404)"
        elif e.code in (401, 403):
            return None, False, "Token de autorización inválido en API de Sucursales"
        return None, False, f"Error HTTP {e.code}"
    except urllib.error.URLError as e:
        return None, False, f"No se pudo conectar con Sucursales: {e.reason}"
    except Exception as e:
        return None, False, f"No se pudo conectar con Sucursales: {e}"


def _obtener_datos_empleados(fecha_desde, fecha_hasta):
    """Consulta la API de Gestión Empleados para el rango de fechas."""
    params = urllib.parse.urlencode({
        'desde': fecha_desde.strftime('%Y-%m-%d'),
        'hasta': fecha_hasta.strftime('%Y-%m-%d')
    })
    url = f"{EMPLEADOS_API_URL.rstrip('/')}/api/finanzas/sueldos?{params}"
    req = urllib.request.Request(url, headers={'X-Api-Key': FINANZAS_API_KEY})
    try:
        with urllib.request.urlopen(req, timeout=3.5) as resp:
            if resp.status == 200:
                data = json.loads(resp.read().decode('utf-8'))
                return data, True, None
            return None, False, f"Respuesta inesperada ({resp.status})"
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None, False, "API de Empleados aún no implementada o ruta inexistente (404)"
        elif e.code in (401, 403):
            return None, False, "Token de autorización inválido en API de Empleados"
        return None, False, f"Error HTTP {e.code}"
    except urllib.error.URLError as e:
        return None, False, f"No se pudo conectar con Empleados: {e.reason}"
    except Exception as e:
        return None, False, f"No se pudo conectar con Empleados: {e}"


@gerente_bp.route('/finanzas')
@gerente_requerido
def finanzas():
    """
    Tablero Financiero General de Mundolimp:
    Consolida:
    - Ingresos: Cobros de Rutas (local) + Ventas de Sucursales (API externa)
    - Gastos: Gastos de Rutas (local) + Gastos de Sucursales (API externa)
              + Sueldos Empleados (API externa) + Pagos a Proveedores y Gastos Generales (local)
    - Resultado Operativo (Ganancia Neta) y Margen de Rentabilidad.
    """
    OFFSET_ARG = timedelta(hours=3)
    hoy = (datetime.utcnow() - OFFSET_ARG).date()
    primer_dia_mes = date(hoy.year, hoy.month, 1)

    # ── Filtros de fecha ──
    fecha_desde_str = request.args.get('fecha_desde', '')
    fecha_hasta_str = request.args.get('fecha_hasta', '')

    try:
        fecha_desde = datetime.strptime(fecha_desde_str, '%Y-%m-%d').date() if fecha_desde_str else primer_dia_mes
    except ValueError:
        fecha_desde = primer_dia_mes

    try:
        fecha_hasta = datetime.strptime(fecha_hasta_str, '%Y-%m-%d').date() if fecha_hasta_str else hoy
    except ValueError:
        fecha_hasta = hoy

    if fecha_desde > fecha_hasta:
        fecha_desde, fecha_hasta = fecha_hasta, fecha_desde

    # Rango UTC para campos DateTime (PagoBoleta.fecha_cobro)
    desde_utc = datetime(fecha_desde.year, fecha_desde.month, fecha_desde.day, 0, 0, 0) + OFFSET_ARG
    hasta_utc = datetime(fecha_hasta.year, fecha_hasta.month, fecha_hasta.day, 23, 59, 59, 999999) + OFFSET_ARG

    # 1. ── COBROS DE RUTAS (LOCAL) ──
    pagos_rutas = PagoBoleta.query.filter(
        PagoBoleta.fecha_cobro >= desde_utc,
        PagoBoleta.fecha_cobro <= hasta_utc
    ).order_by(PagoBoleta.fecha_cobro.desc()).all()

    total_rutas_efectivo = sum(float(p.efectivo or 0) for p in pagos_rutas)
    total_rutas_transferencia = sum(float(p.transferencia or 0) for p in pagos_rutas)
    total_rutas_cheque = sum(float(p.cheque or 0) for p in pagos_rutas)
    total_ingresos_rutas = sum(float(p.total_recibido or 0) for p in pagos_rutas)

    # 2. ── GASTOS DE RUTAS / REPARTIDORES (LOCAL) ──
    gastos_rutas = GastoRepartidor.query.filter(
        GastoRepartidor.fecha >= fecha_desde,
        GastoRepartidor.fecha <= fecha_hasta
    ).order_by(GastoRepartidor.fecha.desc()).all()

    total_gastos_rutas = sum(float(g.monto or 0) for g in gastos_rutas)
    gastos_rutas_por_tipo = {}
    for g in gastos_rutas:
        tipo = g.tipo or 'Otros'
        gastos_rutas_por_tipo[tipo] = gastos_rutas_por_tipo.get(tipo, 0.0) + float(g.monto or 0)

    # 3. ── PROVEEDORES Y GASTOS GENERALES (LOCAL) ──
    gastos_generales = GastoGeneral.query.filter(
        GastoGeneral.fecha >= fecha_desde,
        GastoGeneral.fecha <= fecha_hasta
    ).order_by(GastoGeneral.fecha.desc(), GastoGeneral.id.desc()).all()

    total_gastos_generales = sum(float(g.monto or 0) for g in gastos_generales)
    gastos_generales_por_categoria = {}
    gastos_generales_por_medio = {}
    for g in gastos_generales:
        cat_lbl = g.categoria_label
        gastos_generales_por_categoria[cat_lbl] = gastos_generales_por_categoria.get(cat_lbl, 0.0) + float(g.monto or 0)
        medio = (g.medio_pago or 'efectivo').capitalize()
        gastos_generales_por_medio[medio] = gastos_generales_por_medio.get(medio, 0.0) + float(g.monto or 0)

    # 3b. ── INGRESOS MANUALES (cargados por Gerencia) ──
    ingresos_manuales = IngresoManual.query.filter(
        IngresoManual.fecha >= fecha_desde,
        IngresoManual.fecha <= fecha_hasta
    ).order_by(IngresoManual.fecha.desc(), IngresoManual.id.desc()).all()
    total_ingresos_manuales = sum(float(i.monto or 0) for i in ingresos_manuales)
    manual_por_medio = {'efectivo': 0.0, 'transferencia': 0.0, 'cheque': 0.0}
    for i in ingresos_manuales:
        medio = i.medio_pago if i.medio_pago in manual_por_medio else 'efectivo'
        manual_por_medio[medio] += float(i.monto or 0)

    # 4. ── DATOS EXTERNOS: SUCURSALES ──
    sucursales_data, sucursales_ok, sucursales_err = _obtener_datos_sucursales(fecha_desde, fecha_hasta)
    total_ventas_sucursales = float(sucursales_data.get('total_ventas', 0.0)) if sucursales_ok and sucursales_data else 0.0
    total_gastos_sucursales = float(sucursales_data.get('total_gastos', 0.0)) if sucursales_ok and sucursales_data else 0.0

    # 5. ── DATOS EXTERNOS: EMPLEADOS (SUELDOS) ──
    empleados_data, empleados_ok, empleados_err = _obtener_datos_empleados(fecha_desde, fecha_hasta)
    total_sueldos_empleados = float(empleados_data.get('total_sueldos', 0.0)) if empleados_ok and empleados_data else 0.0

    # 6. ── TOTALES CONSOLIDADOS ──
    total_ingresos = total_ingresos_rutas + total_ventas_sucursales + total_ingresos_manuales
    total_gastos = (
        total_gastos_rutas +
        total_gastos_sucursales +
        total_sueldos_empleados +
        total_gastos_generales
    )
    ganancia_neta = total_ingresos - total_gastos
    margen_ganancia = (ganancia_neta / total_ingresos * 100.0) if total_ingresos > 0 else 0.0

    # 7. ── DISPONIBILIDAD Y LIQUIDEZ POR MEDIO DE PAGO ──
    desglose_suc = sucursales_data.get('desglose_pagos', {}) if (sucursales_ok and sucursales_data) else {}
    suc_efectivo = float(desglose_suc.get('efectivo', 0.0))
    suc_mp = float(desglose_suc.get('mercadopago', 0.0))
    suc_debito = float(desglose_suc.get('debito', 0.0))
    suc_credito = float(desglose_suc.get('credito', 0.0))
    suc_digital = suc_mp + suc_debito + suc_credito

    disponible_efectivo = total_rutas_efectivo + suc_efectivo + manual_por_medio['efectivo']
    disponible_bancos = total_rutas_transferencia + suc_digital + manual_por_medio['transferencia']
    disponible_cheques = total_rutas_cheque + manual_por_medio['cheque']

    pct_disponible_efectivo = (disponible_efectivo / total_ingresos * 100.0) if total_ingresos > 0 else 0.0
    pct_disponible_bancos = (disponible_bancos / total_ingresos * 100.0) if total_ingresos > 0 else 0.0
    pct_disponible_cheques = (disponible_cheques / total_ingresos * 100.0) if total_ingresos > 0 else 0.0

    # Desglose de sueldos (pagos semanales vs adelantos)
    total_sueldos_pagos = float(empleados_data.get('total_pagos', total_sueldos_empleados)) if (empleados_ok and empleados_data) else 0.0
    total_adelantos = float(empleados_data.get('total_adelantos', 0.0)) if (empleados_ok and empleados_data) else 0.0
    detalle_adelantos = empleados_data.get('detalle_adelantos', []) if (empleados_ok and empleados_data) else []

    # Gastos de sucursales por categoría (informativo)
    gastos_fijos_cat_suc = sucursales_data.get('gastos_fijos_por_categoria', {}) if (sucursales_ok and sucursales_data) else {}

    # Formulario para modal de nuevo gasto general
    form_gasto = GastoGeneralForm()

    return render_template(
        'gerente/finanzas.html',
        title='Finanzas y Ganancias — Mundolimp',
        hoy=hoy,
        fecha_desde=fecha_desde,
        fecha_hasta=fecha_hasta,
        # Totales Consolidados
        total_ingresos=total_ingresos,
        total_gastos=total_gastos,
        ganancia_neta=ganancia_neta,
        margen_ganancia=margen_ganancia,
        # Disponibilidad y Liquidez por Medio de Pago
        disponible_efectivo=disponible_efectivo,
        disponible_bancos=disponible_bancos,
        disponible_cheques=disponible_cheques,
        pct_disponible_efectivo=pct_disponible_efectivo,
        pct_disponible_bancos=pct_disponible_bancos,
        pct_disponible_cheques=pct_disponible_cheques,
        suc_efectivo=suc_efectivo,
        suc_digital=suc_digital,
        suc_mp=suc_mp,
        suc_debito=suc_debito,
        suc_credito=suc_credito,
        # Desglose Rutas
        total_ingresos_rutas=total_ingresos_rutas,
        total_rutas_efectivo=total_rutas_efectivo,
        total_rutas_transferencia=total_rutas_transferencia,
        total_rutas_cheque=total_rutas_cheque,
        pagos_rutas=pagos_rutas,
        total_gastos_rutas=total_gastos_rutas,
        gastos_rutas=gastos_rutas,
        gastos_rutas_por_tipo=gastos_rutas_por_tipo,
        # Desglose Gastos Generales / Proveedores
        total_gastos_generales=total_gastos_generales,
        gastos_generales=gastos_generales,
        gastos_generales_por_categoria=gastos_generales_por_categoria,
        gastos_generales_por_medio=gastos_generales_por_medio,
        form_gasto=form_gasto,
        # Ingresos manuales
        ingresos_manuales=ingresos_manuales,
        total_ingresos_manuales=total_ingresos_manuales,
        manual_por_medio=manual_por_medio,
        categorias_ingreso=IngresoManual.CATEGORIAS_LABELS,
        # Sucursales
        sucursales_ok=sucursales_ok,
        sucursales_err=sucursales_err,
        sucursales_data=sucursales_data,
        total_ventas_sucursales=total_ventas_sucursales,
        total_gastos_sucursales=total_gastos_sucursales,
        gastos_fijos_cat_suc=gastos_fijos_cat_suc,
        # Empleados
        empleados_ok=empleados_ok,
        empleados_err=empleados_err,
        empleados_data=empleados_data,
        total_sueldos_empleados=total_sueldos_empleados,
        total_sueldos_pagos=total_sueldos_pagos,
        total_adelantos=total_adelantos,
        detalle_adelantos=detalle_adelantos
    )


def _redirect_finanzas(tab=None):
    """Vuelve al tablero manteniendo el rango de fechas que se estaba mirando."""
    desde = request.form.get('filter_desde', '')
    hasta = request.form.get('filter_hasta', '')
    params = {}
    if desde and hasta:
        params = {'fecha_desde': desde, 'fecha_hasta': hasta}
    url = url_for('gerente.finanzas', **params)
    return redirect(url + (f'#{tab}' if tab else ''))


def _leer_ingreso_form():
    """Lee y valida el formulario de ingreso manual. Devuelve (datos, error)."""
    try:
        fecha = datetime.strptime(request.form.get('fecha', ''), '%Y-%m-%d').date()
    except ValueError:
        return None, 'La fecha no es válida.'
    categoria = request.form.get('categoria', '')
    if categoria not in IngresoManual.CATEGORIAS_LABELS:
        return None, 'Elegí una categoría.'
    concepto = (request.form.get('concepto') or '').strip()
    if not concepto:
        return None, 'Escribí el concepto del ingreso.'
    try:
        monto = a_decimal(request.form.get('monto'))
    except ValueError:
        monto = None
    if monto is None or monto <= 0:
        return None, 'El monto tiene que ser mayor a 0 (por ejemplo 45.000 o 45.000,50).'
    medio = request.form.get('medio_pago', 'efectivo')
    if medio not in IngresoManual.MEDIOS_PAGO:
        medio = 'efectivo'
    return dict(
        fecha=fecha, categoria=categoria, concepto=concepto[:255], monto=monto, medio_pago=medio,
        comprobante_nro=(request.form.get('comprobante_nro') or '').strip()[:100] or None,
        notas=(request.form.get('notas') or '').strip() or None,
    ), None


@gerente_bp.route('/finanzas/ingresos/nuevo', methods=['POST'])
@gerente_requerido
def nuevo_ingreso_manual():
    """Registra un ingreso de dinero cargado a mano por Gerencia."""
    datos, error = _leer_ingreso_form()
    if error:
        flash(f'No se guardó el ingreso: {error}', 'danger')
    else:
        ingreso = IngresoManual(creado_por_id=current_user.id, **datos)
        db.session.add(ingreso)
        db.session.commit()
        flash(f'Ingreso "{ingreso.concepto}" por ${ingreso.monto:,.2f} registrado.'.replace(',', 'X').replace('.', ',').replace('X', '.'), 'success')
    return _redirect_finanzas('ingresos')


@gerente_bp.route('/finanzas/ingresos/<int:ingreso_id>/editar', methods=['POST'])
@gerente_requerido
def editar_ingreso_manual(ingreso_id):
    ingreso = IngresoManual.query.get_or_404(ingreso_id)
    datos, error = _leer_ingreso_form()
    if error:
        flash(f'No se actualizó el ingreso: {error}', 'danger')
    else:
        for k, v in datos.items():
            setattr(ingreso, k, v)
        db.session.commit()
        flash(f'Ingreso "{ingreso.concepto}" actualizado.', 'success')
    return _redirect_finanzas('ingresos')


@gerente_bp.route('/finanzas/ingresos/<int:ingreso_id>/eliminar', methods=['POST'])
@gerente_requerido
def eliminar_ingreso_manual(ingreso_id):
    ingreso = IngresoManual.query.get_or_404(ingreso_id)
    concepto = ingreso.concepto
    db.session.delete(ingreso)
    db.session.commit()
    flash(f'Ingreso "{concepto}" eliminado.', 'success')
    return _redirect_finanzas('ingresos')


@gerente_bp.route('/finanzas/gastos/nuevo', methods=['POST'])
@gerente_requerido
def nuevo_gasto_general():
    """Registra un nuevo gasto general o pago a proveedor."""
    form = GastoGeneralForm()
    fecha_desde = request.form.get('filter_desde', '')
    fecha_hasta = request.form.get('filter_hasta', '')

    if form.validate_on_submit():
        gasto = GastoGeneral(
            fecha=form.fecha.data,
            categoria=form.categoria.data,
            concepto=form.concepto.data.strip(),
            monto=form.monto.data,
            medio_pago=form.medio_pago.data,
            comprobante_nro=form.comprobante_nro.data.strip() if form.comprobante_nro.data else None,
            notas=form.notas.data.strip() if form.notas.data else None,
            creado_por_id=current_user.id
        )
        db.session.add(gasto)
        db.session.commit()
        flash(f'Gasto / Pago "{gasto.concepto}" por ${float(gasto.monto):,.2f} registrado exitosamente.', 'success')
    else:
        errores = [f"{campo}: {', '.join(msgs)}" for campo, msgs in form.errors.items()]
        flash(f'Error al registrar gasto: {"; ".join(errores)}', 'danger')

    redirect_url = url_for('gerente.finanzas')
    if fecha_desde and fecha_hasta:
        redirect_url += f"?fecha_desde={fecha_desde}&fecha_hasta={fecha_hasta}"
    return redirect(redirect_url)


@gerente_bp.route('/finanzas/gastos/<int:gasto_id>/editar', methods=['POST'])
@gerente_requerido
def editar_gasto_general(gasto_id):
    """Edita un gasto general existente."""
    gasto = GastoGeneral.query.get_or_404(gasto_id)
    fecha_desde = request.form.get('filter_desde', '')
    fecha_hasta = request.form.get('filter_hasta', '')

    form = GastoGeneralForm()
    if form.validate_on_submit():
        gasto.fecha = form.fecha.data
        gasto.categoria = form.categoria.data
        gasto.concepto = form.concepto.data.strip()
        gasto.monto = form.monto.data
        gasto.medio_pago = form.medio_pago.data
        gasto.comprobante_nro = form.comprobante_nro.data.strip() if form.comprobante_nro.data else None
        gasto.notas = form.notas.data.strip() if form.notas.data else None
        db.session.commit()
        flash(f'Gasto "{gasto.concepto}" actualizado correctamente.', 'success')
    else:
        errores = [f"{campo}: {', '.join(msgs)}" for campo, msgs in form.errors.items()]
        flash(f'Error al actualizar gasto: {"; ".join(errores)}', 'danger')

    redirect_url = url_for('gerente.finanzas')
    if fecha_desde and fecha_hasta:
        redirect_url += f"?fecha_desde={fecha_desde}&fecha_hasta={fecha_hasta}"
    return redirect(redirect_url)


@gerente_bp.route('/finanzas/gastos/<int:gasto_id>/eliminar', methods=['POST'])
@gerente_requerido
def eliminar_gasto_general(gasto_id):
    """Elimina un gasto general."""
    gasto = GastoGeneral.query.get_or_404(gasto_id)
    fecha_desde = request.form.get('filter_desde', '')
    fecha_hasta = request.form.get('filter_hasta', '')

    concepto = gasto.concepto
    monto = float(gasto.monto)
    db.session.delete(gasto)
    db.session.commit()
    flash(f'Gasto "{concepto}" (${monto:,.2f}) eliminado exitosamente.', 'info')

    redirect_url = url_for('gerente.finanzas')
    if fecha_desde and fecha_hasta:
        redirect_url += f"?fecha_desde={fecha_desde}&fecha_hasta={fecha_hasta}"
    return redirect(redirect_url)

