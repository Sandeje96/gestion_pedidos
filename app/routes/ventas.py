# -*- coding: utf-8 -*-
"""
Blueprint para el panel de ventas (vendedores).
"""

from flask import Blueprint, render_template, redirect, url_for, flash, request, jsonify
from flask_login import login_required, current_user
from app import db, socketio
from app.models.cliente import Cliente
from app.models.pedido import Pedido
from app.models.producto import Producto
from app.models.boleta import Boleta, PagoBoleta
from app.forms.cliente_forms import ClienteForm
from app.forms.pedido_forms import PedidoForm, EditarPedidoForm
from app.montos import a_decimal
from app.stock_pedidos import cambiar_estado
from datetime import datetime, date, timedelta
from decimal import Decimal, InvalidOperation
from functools import wraps
from sqlalchemy import func

# Crear el Blueprint
ventas_bp = Blueprint('ventas', __name__)


def vendedor_requerido(f):
    """
    Decorador para verificar que el usuario sea vendedor.
    """
    @wraps(f)
    @login_required
    def decorated_function(*args, **kwargs):
        if not current_user.es_vendedor():
            flash('No tienes permisos para acceder a esta sección', 'danger')
            return redirect(url_for('index'))
        return f(*args, **kwargs)
    return decorated_function


def vendedor_o_gerente_requerido(f):
    """
    Decorador para verificar que el usuario sea Vendedor o Gerente.
    """
    @wraps(f)
    @login_required
    def decorated_function(*args, **kwargs):
        if not (current_user.es_vendedor() or current_user.es_gerente()):
            flash('No tienes permisos para acceder a esta sección', 'danger')
            return redirect(url_for('index'))
        return f(*args, **kwargs)
    return decorated_function


def gerente_requerido(f):
    """
    Decorador para verificar que el usuario sea exclusivamente Gerente.
    """
    @wraps(f)
    @login_required
    def decorated_function(*args, **kwargs):
        if not current_user.es_gerente():
            flash('Solo el usuario Gerente tiene permisos para realizar esta acción.', 'danger')
            return redirect(url_for('index'))
        return f(*args, **kwargs)
    return decorated_function


# ─────────────────────────────────────────────
# SECCIÓN: AJUSTE PARCIAL DE CANTIDAD
# ─────────────────────────────────────────────

@ventas_bp.route('/pedido/<int:pedido_id>/resolver-ajuste', methods=['POST'])
@vendedor_requerido
def resolver_ajuste(pedido_id):
    """
    Ventas resuelve una solicitud de ajuste de cantidad propuesta por Fábrica.
    Acciones:
      - 'aprobar': acepta la cantidad propuesta (o una nueva cantidad si contraproponemos).
      - 'rechazar': rechaza la propuesta; la cantidad original queda intacta.
    """
    from app.models.mensaje_pedido import MensajePedido

    pedido = Pedido.query.get_or_404(pedido_id)

    if pedido.destinatario != 'fabrica':
        return jsonify({'success': False, 'error': 'Pedido no pertenece a fábrica'}), 403

    if not pedido.ajuste_pendiente:
        return jsonify({'success': False, 'error': 'No hay ajuste pendiente en este pedido'}), 400

    data = request.get_json(force=True, silent=True) or {}
    accion = data.get('accion')  # 'aprobar' | 'rechazar'
    nueva_cantidad_raw = data.get('nueva_cantidad')
    nota_respuesta = data.get('nota', '').strip() or None

    if accion not in ['aprobar', 'rechazar']:
        return jsonify({'success': False, 'error': 'Acción inválida. Use "aprobar" o "rechazar"'}), 400

    try:
        cantidad_original = float(pedido.cantidad)
        cantidad_propuesta_fab = float(pedido.cantidad_propuesta) if pedido.cantidad_propuesta else None

        if accion == 'aprobar':
            if nueva_cantidad_raw is not None:
                try:
                    nueva_cantidad = float(nueva_cantidad_raw)
                    if nueva_cantidad <= 0:
                        raise ValueError
                except (TypeError, ValueError):
                    return jsonify({'success': False, 'error': 'Nueva cantidad inválida'}), 400
            else:
                nueva_cantidad = None

            cantidad_final = nueva_cantidad if nueva_cantidad is not None else cantidad_propuesta_fab
            pedido.aprobar_ajuste(nueva_cantidad)

            texto_mensaje = (
                f"✅ AJUSTE APROBADO por Ventas\n"
                f"• Cantidad original: {cantidad_original:g} {pedido.unidad or ''}\n"
                f"• Cantidad propuesta por Fábrica: {cantidad_propuesta_fab:g} {pedido.unidad or ''}\n"
                f"• Cantidad APROBADA: {cantidad_final:g} {pedido.unidad or ''}"
            )
            if nota_respuesta:
                texto_mensaje += f"\n• Nota: {nota_respuesta}"
            tipo_mensaje = 'ajuste_aprobado'

        else:  # rechazar
            pedido.rechazar_ajuste()
            texto_mensaje = (
                f"❌ AJUSTE RECHAZADO por Ventas\n"
                f"• Cantidad original mantiene: {cantidad_original:g} {pedido.unidad or ''}\n"
                f"• Propuesta de Fábrica ({cantidad_propuesta_fab:g}) fue rechazada"
            )
            if nota_respuesta:
                texto_mensaje += f"\n• Motivo: {nota_respuesta}"
            tipo_mensaje = 'ajuste_rechazado'

        # Notificar a Fábrica
        pedido.visto_por_fabrica = False

        mensaje = MensajePedido(
            pedido_id=pedido.id,
            usuario_id=current_user.id,
            mensaje=texto_mensaje,
            tipo=tipo_mensaje,
            leido=False
        )
        db.session.add(mensaje)
        db.session.commit()

        socketio.emit('pedido_ajuste_resuelto', {
            'pedido': pedido.to_dict(),
            'accion': accion,
            'resuelto_por': current_user.nombre,
        }, namespace='/')

        return jsonify({
            'success': True,
            'message': f'Ajuste {"aprobado" if accion == "aprobar" else "rechazado"} correctamente',
            'pedido': pedido.to_dict()
        })

    except Exception as e:
        db.session.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500


@ventas_bp.route('/dashboard')
@vendedor_requerido
def dashboard():
    """
    Panel principal del vendedor.
    Muestra TODOS los clientes con sus pedidos agrupados por ruta (unificado para todos los vendedores).
    """
    return render_template('ventas/dashboard.html', title='Panel de Ventas',
                           solo_lectura=False, **datos_panel_ventas())


def datos_panel_ventas():
    """Datos del Panel de Ventas. Lo usa VENTAS y también Gerencia (en modo solo lectura)."""

    
    # Obtener clientes activos EXCLUYENDO los de la ruta SUCURSALES (esos son del panel de sucursal)
    clientes = Cliente.query.join(Pedido).filter(
        Cliente.activo == True,
        Cliente.ruta != 'SUCURSALES',
        Pedido.archivado == False
    ).distinct().order_by(Cliente.ruta, Cliente.nombre).all()
    
    # Agrupar clientes por ruta
    from collections import defaultdict
    clientes_por_ruta = defaultdict(list)
    for cliente in clientes:
        clientes_por_ruta[cliente.ruta].append(cliente)
    
    # Convertir a dict normal y ordenar rutas
    clientes_por_ruta = dict(sorted(clientes_por_ruta.items()))
    
    # Estadísticas rápidas — solo pedidos de clientes que NO son SUCURSALES
    total_clientes = len(clientes)
    total_pedidos = Pedido.query.join(Cliente).filter(
        Pedido.archivado == False,
        Cliente.ruta != 'SUCURSALES'
    ).count()
    pedidos_pendientes = Pedido.query.join(Cliente).filter(
        Pedido.archivado == False,
        Pedido.estado == 'pendiente',
        Cliente.ruta != 'SUCURSALES'
    ).count()
    pedidos_completados = Pedido.query.join(Cliente).filter(
        Pedido.archivado == False,
        Pedido.estado == 'completado',
        Cliente.ruta != 'SUCURSALES'
    ).count()

    # Notificaciones sin leer — solo de pedidos de clientes que NO son SUCURSALES
    pedidos_no_leidos = Pedido.query.join(Cliente).filter(
        Pedido.archivado == False,
        Pedido.observaciones_fabrica.isnot(None),
        Pedido.visto_por_vendedor == False,
        Cliente.ruta != 'SUCURSALES'
    ).count()

    # Calcular litros totales por ruta (pedidos no archivados y no cancelados)
    litros_por_ruta = {}
    for ruta in clientes_por_ruta.keys():
        total = db.session.query(func.sum(Pedido.cantidad)).join(Cliente).filter(
            Cliente.ruta == ruta,
            Pedido.archivado == False,
            Pedido.estado != 'cancelado'
        ).scalar()
        litros_por_ruta[ruta] = float(total) if total else 0.0

    # Dinero en pedidos por ruta (pedidos no archivados y no cancelados).
    # Los pedidos viejos sin monto se cuentan aparte para avisar.
    monto_por_ruta = {}
    sin_monto_por_ruta = {}
    for ruta in clientes_por_ruta.keys():
        base = db.session.query(Pedido).join(Cliente).filter(
            Cliente.ruta == ruta,
            Pedido.archivado == False,
            Pedido.estado != 'cancelado'
        )
        total = base.with_entities(func.sum(Pedido.monto)).scalar()
        monto_por_ruta[ruta] = float(total) if total else 0.0
        sin_monto_por_ruta[ruta] = base.filter(Pedido.monto.is_(None)).count()

    return dict(
        clientes_por_ruta=clientes_por_ruta,
        litros_por_ruta=litros_por_ruta,
        monto_por_ruta=monto_por_ruta,
        sin_monto_por_ruta=sin_monto_por_ruta,
        total_clientes=total_clientes,
        total_pedidos=total_pedidos,
        pedidos_pendientes=pedidos_pendientes,
        pedidos_completados=pedidos_completados,
        pedidos_no_leidos=pedidos_no_leidos,
        Pedido=Pedido
    )


@ventas_bp.route('/cliente/nuevo', methods=['GET', 'POST'])
@vendedor_requerido
def nuevo_cliente():
    """
    Crear un nuevo cliente.
    """
    form = ClienteForm()
    
    if form.validate_on_submit():
        # Crear nuevo cliente
        cliente = Cliente(
            nombre=form.nombre.data,
            telefono=form.telefono.data,
            direccion=form.direccion.data,
            ruta=form.ruta.data,
            notas=form.notas.data,
            creado_por_id=current_user.id
        )
        
        db.session.add(cliente)
        db.session.commit()
        
        flash(f'Cliente "{cliente.nombre}" creado exitosamente en {cliente.ruta}', 'success')
        return redirect(url_for('ventas.clientes'))
    
    return render_template(
        'ventas/cliente_form.html',
        form=form,
        title='Nuevo Cliente',
        accion='Crear'
    )

@ventas_bp.route('/clientes', methods=['GET'])
@vendedor_requerido
def clientes():
    """
    Directorio de todos los clientes activos.
    Permite visualizar, editar y eliminar clientes.
    """
    # Obtener clientes activos EXCLUYENDO los de la ruta SUCURSALES
    clientes = Cliente.query.filter(
        Cliente.activo == True,
        Cliente.ruta != 'SUCURSALES'
    ).order_by(Cliente.ruta, Cliente.nombre).all()
    
    return render_template(
        'ventas/clientes.html',
        title='Directorio de Clientes',
        clientes=clientes
    )


@ventas_bp.route('/cliente/<int:cliente_id>/editar', methods=['GET', 'POST'])
@vendedor_requerido
def editar_cliente(cliente_id):
    """
    Editar un cliente existente.
    Cualquier vendedor puede editar cualquier cliente.
    """
    cliente = Cliente.query.get_or_404(cliente_id)
    
    form = ClienteForm(obj=cliente)
    
    if form.validate_on_submit():
        cliente.nombre = form.nombre.data
        cliente.telefono = form.telefono.data
        cliente.direccion = form.direccion.data
        cliente.ruta = form.ruta.data
        cliente.notas = form.notas.data
        cliente.fecha_actualizacion = datetime.utcnow()
        
        db.session.commit()
        
        flash(f'Cliente "{cliente.nombre}" actualizado exitosamente', 'success')
        return redirect(url_for('ventas.clientes'))
    
    return render_template(
        'ventas/cliente_form.html',
        form=form,
        title='Editar Cliente',
        accion='Actualizar',
        cliente=cliente
    )

@ventas_bp.route('/cliente/<int:cliente_id>/eliminar', methods=['POST'])
@vendedor_requerido
def eliminar_cliente(cliente_id):
    """
    Eliminar un cliente (baja lógica).
    """
    cliente = Cliente.query.get_or_404(cliente_id)
    
    # Baja lógica
    cliente.activo = False
    cliente.fecha_actualizacion = datetime.utcnow()
    
    # Archivar/cancelar pedidos activos del cliente si los tuviera
    pedidos_activos = Pedido.query.filter_by(cliente_id=cliente.id, archivado=False).all()
    for pedido in pedidos_activos:
        estado_anterior = pedido.estado
        pedido.estado = 'cancelado'
        cambiar_estado(pedido, estado_anterior, current_user.id)  # si estaba completado, vuelve el stock
        if not pedido.notas_vendedor:
            pedido.notas_vendedor = '[Cliente eliminado]'
        else:
            pedido.notas_vendedor += ' [Cliente eliminado]'
        pedido.archivar('Cancelado por eliminación de cliente')
        
    db.session.commit()
    
    flash(f'Cliente "{cliente.nombre}" eliminado exitosamente', 'success')
    return redirect(url_for('ventas.clientes'))


@ventas_bp.route('/pedido/nuevo', methods=['GET', 'POST'])
@vendedor_requerido
def nuevo_pedido():
    """
    Crear uno o varios pedidos nuevos para un cliente.
    """
    form = PedidoForm()
    
    if request.method == 'POST':
        # Validar cliente
        cliente_id = request.form.get('cliente_id', type=int)
        
        if not cliente_id or cliente_id == 0:
            flash('Debes seleccionar un cliente', 'danger')
            return render_template('ventas/pedido_form.html', form=form, title='Nuevo Pedido', accion='Crear')
        
        # NUEVO SISTEMA: producto_id + presentacion + cantidad_envases
        producto_ids = request.form.getlist('producto_ids[]')
        presentaciones = request.form.getlist('presentaciones[]')
        cantidades_envases = request.form.getlist('cantidades_envases[]')
        notas_fabrica = request.form.getlist('notas_fabrica[]')
        notas_admin = request.form.getlist('notas_admin[]')
        notas_legacy = request.form.getlist('notas[]')
        montos_txt = request.form.getlist('montos[]')          # formulario viejo (por si quedó abierto)
        precios_txt = request.form.getlist('precios_litro[]')

        # Tabla de conversión presentacion -> litros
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

        # Validar que haya al menos un producto
        tiene_producto = any(p for p in producto_ids if p and p.strip())
        if not tiene_producto:
            flash('Debes agregar al menos un pedido con producto', 'warning')
            productos_disponibles = Producto.query.filter_by(disponible=True).order_by(Producto.nombre).all()
            return render_template('ventas/pedido_form.html', form=form, title='Nuevo Pedido', accion='Crear', productos_disponibles=productos_disponibles)

        # El precio por litro de cada producto es obligatorio (el monto se calcula solo).
        # Se valida todo antes de crear nada.
        precios, montos = [], []
        for i, pid_str in enumerate(producto_ids):
            if not pid_str or not pid_str.strip():
                precios.append(None); montos.append(None)
                continue
            precio = monto = None
            try:
                if i < len(precios_txt):
                    precio = a_decimal(precios_txt[i])
                elif i < len(montos_txt):
                    monto = a_decimal(montos_txt[i])
            except ValueError:
                pass
            if precio is None and monto is None:
                flash(f'Falta el precio por litro del producto #{i + 1} (o no es un número válido). '
                      'Escribilo así: 2500 o 2.500 o 2.500,50', 'danger')
                productos_disponibles = Producto.query.filter_by(disponible=True).order_by(Producto.nombre).all()
                return render_template('ventas/pedido_form.html', form=form, title='Nuevo Pedido', accion='Crear',
                                       productos_disponibles=productos_disponibles)
            precios.append(precio); montos.append(monto)

        # Crear múltiples pedidos
        pedidos_creados = []
        total_items = len(producto_ids)

        for i in range(total_items):
            pid_str = producto_ids[i] if i < len(producto_ids) else ''
            if not pid_str or not pid_str.strip():
                continue

            try:
                producto_obj = Producto.query.get(int(pid_str))
            except (ValueError, TypeError):
                continue
            if not producto_obj:
                continue

            presentacion = presentaciones[i] if i < len(presentaciones) else '1litro'
            if presentacion not in LITROS_POR_PRESENTACION:
                presentacion = '1litro'

            factor = LITROS_POR_PRESENTACION[presentacion]

            try:
                envases = float(cantidades_envases[i]) if i < len(cantidades_envases) and cantidades_envases[i] else 1.0
            except (ValueError, TypeError):
                envases = 1.0

            litros_totales = round(envases * factor, 4)
            if precios[i] is not None:
                montos[i] = (precios[i] * Decimal(str(litros_totales))).quantize(Decimal('0.01'))
            nota_f = notas_fabrica[i].strip() if i < len(notas_fabrica) and notas_fabrica[i] and notas_fabrica[i].strip() else None
            nota_a = notas_admin[i].strip() if i < len(notas_admin) and notas_admin[i] and notas_admin[i].strip() else None
            # Fallback de compatibilidad si viniera campo legacy notas[]
            if not nota_f and not nota_a and i < len(notas_legacy) and notas_legacy[i] and notas_legacy[i].strip():
                nota_f = notas_legacy[i].strip()

            try:
                pedido = Pedido(
                    cliente_id=cliente_id,
                    producto_nombre=producto_obj.nombre,
                    producto_id=producto_obj.id,
                    cantidad=litros_totales,
                    unidad='litros',
                    presentacion=presentacion,
                    cantidad_envases=envases,
                    litros_por_presentacion=factor,
                    monto=montos[i],
                    precio_litro=precios[i],
                    estado='pendiente',
                    notas_vendedor=nota_f,
                    notas_administracion=nota_a,
                    modificado=False,
                    visto_por_fabrica=False,
                    esperando_contestacion=False
                )
                db.session.add(pedido)
                pedidos_creados.append(pedido)
                
            except Exception as e:
                flash(f'Error en pedido #{i+1}: {str(e)}', 'danger')
                db.session.rollback()
                return render_template('ventas/pedido_form.html', form=form, title='Nuevo Pedido', accion='Crear')
        
        # Guardar todos los pedidos
        try:
            db.session.commit()
            
            # Emitir eventos de WebSocket para cada pedido
            for pedido in pedidos_creados:
                socketio.emit('nuevo_pedido', {
                    'pedido': pedido.to_dict()
                }, namespace='/')
            
            total_pedidos = len(pedidos_creados)
            cliente = Cliente.query.get(cliente_id)
            
            flash(f'✅ Se crearon {total_pedidos} pedido(s) para {cliente.nombre}', 'success')
            return redirect(url_for('ventas.dashboard'))
            
        except Exception as e:
            db.session.rollback()
            flash(f'Error al guardar pedidos: {str(e)}', 'danger')
            return render_template('ventas/pedido_form.html', form=form, title='Nuevo Pedido', accion='Crear')
    
    # Cargar lista de productos disponibles para el selector
    productos_disponibles = Producto.query.filter_by(disponible=True).order_by(Producto.nombre).all()
    return render_template(
        'ventas/pedido_form.html',
        form=form,
        title='Nuevo Pedido',
        accion='Crear',
        productos_disponibles=productos_disponibles
    )


@ventas_bp.route('/pedido/<int:pedido_id>/editar', methods=['GET', 'POST'])
@vendedor_requerido
def editar_pedido(pedido_id):
    """
    Editar un pedido existente.
    Cualquier vendedor puede editar cualquier pedido.
    """
    pedido = Pedido.query.get_or_404(pedido_id)
    
    # Guardar valores anteriores para detectar cambios
    notas_anteriores = pedido.notas_vendedor
    
    form = EditarPedidoForm(obj=pedido)
    
    if form.validate_on_submit():
        pedido.producto_nombre = form.producto_nombre.data
        pedido.cantidad = form.cantidad.data
        pedido.unidad = form.unidad.data
        pedido.notas_vendedor = form.notas_vendedor.data
        pedido.notas_administracion = form.notas_administracion.data
        try:
            monto = a_decimal(request.form.get('monto'))
        except ValueError:
            monto = None
        if monto is None:
            flash('Falta el monto del pedido (o no es un número válido). Escribilo así: 45000 o 45.000,50', 'danger')
            return render_template('ventas/editar_pedido.html', form=form, pedido=pedido,
                                   title='Editar Pedido', monto_txt=request.form.get('monto', ''))
        pedido.monto = monto
        
        # Si cambió algo, marcar como modificado
        pedido.modificado = True
        pedido.visto_por_fabrica = False
        
        # NUEVO: Si el vendedor agregó o cambió notas para fábrica, guardar mensaje
        if form.notas_vendedor.data and form.notas_vendedor.data != notas_anteriores:
            from app.models.mensaje_pedido import MensajePedido
            
            mensaje = MensajePedido(
                pedido_id=pedido.id,
                usuario_id=current_user.id,
                mensaje=form.notas_vendedor.data,
                tipo='vendedor',
                leido=False
            )
            db.session.add(mensaje)
            pedido.esperando_contestacion = False
        
        pedido.fecha_actualizacion = datetime.utcnow()
        
        db.session.commit()
        
        # Emitir evento de WebSocket
        socketio.emit('pedido_modificado', {
            'pedido': pedido.to_dict()
        }, namespace='/')
        
        flash('Pedido actualizado correctamente', 'success')
        return redirect(url_for('ventas.dashboard'))
    
    monto_txt = ''
    if pedido.monto is not None:
        monto_txt = f'{pedido.monto:,.2f}'.replace(',', 'X').replace('.', ',').replace('X', '.')
        if monto_txt.endswith(',00'):
            monto_txt = monto_txt[:-3]
    return render_template(
        'ventas/editar_pedido.html',
        form=form,
        pedido=pedido,
        title='Editar Pedido',
        monto_txt=monto_txt
    )


@ventas_bp.route('/pedido/<int:pedido_id>/eliminar', methods=['POST'])
@vendedor_requerido
def eliminar_pedido(pedido_id):
    """
    Eliminar un pedido.
    Cualquier vendedor puede eliminar cualquier pedido.
    """
    pedido = Pedido.query.get_or_404(pedido_id)
    
    # Guardar datos antes de eliminar
    pedido_info = {
        'id': pedido.id,
        'producto_nombre': pedido.producto_nombre,
        'cliente_id': pedido.cliente_id
    }
    
    # Eliminar el pedido
    db.session.delete(pedido)
    db.session.commit()
    
    # Emitir evento WebSocket
    socketio.emit('pedido_eliminado', {
        'pedido_id': pedido_info['id'],
        'cliente_id': pedido_info['cliente_id']
    }, namespace='/')
    
    flash(f'Pedido eliminado correctamente', 'success')
    return redirect(url_for('ventas.dashboard'))

@ventas_bp.route('/pedido/<int:pedido_id>/toggle-despachado', methods=['POST'])
@vendedor_requerido
def toggle_despachado(pedido_id):
    """
    AJAX: Alterna el estado despachado (SI/NO) de un pedido individual.
    """
    pedido = Pedido.query.get_or_404(pedido_id)

    try:
        pedido.despachado = not pedido.despachado
        pedido.fecha_actualizacion = datetime.utcnow()
        db.session.commit()

        # Notificar en tiempo real
        socketio.emit('pedido_actualizado', {
            'pedido': pedido.to_dict(),
            'despacho_cambiado': True,
        }, namespace='/')

        return jsonify({
            'success': True,
            'despachado': pedido.despachado,
            'pedido_id': pedido.id
        })
    except Exception as e:
        db.session.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500


@ventas_bp.route('/cliente/<int:cliente_id>/despachar-todos', methods=['POST'])
@vendedor_requerido
def despachar_todos(cliente_id):
    """
    AJAX: Marca como despachado=True todos los pedidos activos de un cliente.
    """
    cliente = Cliente.query.get_or_404(cliente_id)
    pedidos = Pedido.query.filter_by(cliente_id=cliente_id, archivado=False).all()

    try:
        actualizados = 0
        for pedido in pedidos:
            if not pedido.despachado:
                pedido.despachado = True
                pedido.fecha_actualizacion = datetime.utcnow()
                actualizados += 1

        db.session.commit()

        # Notificar cada pedido actualizado
        for pedido in pedidos:
            socketio.emit('pedido_actualizado', {
                'pedido': pedido.to_dict(),
                'despacho_cambiado': True,
            }, namespace='/')

        return jsonify({
            'success': True,
            'actualizados': actualizados,
            'cliente_id': cliente_id
        })
    except Exception as e:
        db.session.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500


@ventas_bp.route('/pedido/<int:pedido_id>/marcar-leido', methods=['POST'])
@vendedor_requerido
def marcar_pedido_leido(pedido_id):
    """
    Marcar las observaciones de fábrica como leídas por el vendedor.
    Cualquier vendedor puede marcar como leído.
    """
    pedido = Pedido.query.get_or_404(pedido_id)
    
    # Marcar como visto
    pedido.marcar_como_visto_por_vendedor()
    pedido.esperando_contestacion = False  # <--- AGREGAR ESTA LÍNEA
    db.session.commit()
    
    return jsonify({'success': True, 'pedido_id': pedido.id})

@ventas_bp.route('/pedido/<int:pedido_id>/mensajes')
@vendedor_requerido
def ver_mensajes_pedido(pedido_id):
    """
    Ver historial de mensajes de un pedido.
    """
    pedido = Pedido.query.get_or_404(pedido_id)
    
    from app.models.mensaje_pedido import MensajePedido
    mensajes = MensajePedido.query.filter_by(pedido_id=pedido_id).order_by(MensajePedido.fecha_creacion.asc()).all()
    
    return render_template(
        'ventas/mensajes_pedido.html',
        pedido=pedido,
        mensajes=mensajes,
        title=f'Conversación - Pedido #{pedido.id}'
    )

@ventas_bp.route('/cerrar-semana', methods=['POST'])
@vendedor_requerido
def cerrar_semana():
    """
    Cierra la semana actual archivando todos los pedidos activos.
    """
    from datetime import datetime
    
    # Generar nombre de semana (Ej: "Semana 2026-1F")
    fecha_actual = datetime.utcnow()

    # Obtener mes
    mes_numero = fecha_actual.month
    meses_letras = {
        1: 'E',   # Enero
        2: 'F',   # Febrero
        3: 'M',   # Marzo
        4: 'A',   # Abril
        5: 'MY',  # Mayo
        6: 'JN',  # Junio
        7: 'JL',  # Julio
        8: 'AG',  # Agosto
        9: 'S',   # Septiembre
        10: 'O',  # Octubre
        11: 'N',  # Noviembre
        12: 'D'   # Diciembre
    }
    mes_letra = meses_letras[mes_numero]

    # Calcular número de semana dentro del mes
    dia_del_mes = fecha_actual.day
    numero_semana_mes = ((dia_del_mes - 1) // 7) + 1

    # Formato: Semana YYYY-#L (ej: Semana 2026-1F)
    nombre_semana = f"Semana {fecha_actual.year}-{numero_semana_mes}{mes_letra}"
    
    # Obtener solo los pedidos de clientes que NO son SUCURSALES
    # Los pedidos de sucursales tienen su propio ciclo de vida y no deben archivarse aquí
    pedidos_activos = Pedido.query.join(Cliente).filter(
        Pedido.archivado == False,
        Cliente.ruta != 'SUCURSALES'
    ).all()
    
    if not pedidos_activos:
        flash('No hay pedidos activos para archivar', 'warning')
        return redirect(url_for('ventas.dashboard'))
    
    # Archivar los pedidos de ventas
    total_archivados = 0
    for pedido in pedidos_activos:
        pedido.archivar(nombre_semana)
        total_archivados += 1
    
    db.session.commit()
    
    # Emitir evento de WebSocket para notificar a fábrica
    socketio.emit('semana_cerrada', {
        'semana': nombre_semana,
        'total_archivados': total_archivados,
        'mensaje': f'Se archivaron {total_archivados} pedidos de {nombre_semana}'
    }, namespace='/')
    
    flash(f'✅ Semana cerrada: {total_archivados} pedidos archivados en "{nombre_semana}"', 'success')
    return redirect(url_for('ventas.dashboard'))


@ventas_bp.route('/cerrar-semana-ruta/<path:ruta_nombre>', methods=['POST'])
@vendedor_requerido
def cerrar_semana_ruta(ruta_nombre):
    """
    Cierra la semana actual para una ruta específica,
    archivando únicamente los pedidos activos de esa ruta.
    """
    from datetime import datetime

    # Generar nombre de semana (misma lógica que cerrar_semana)
    fecha_actual = datetime.utcnow()
    mes_numero = fecha_actual.month
    meses_letras = {
        1: 'E', 2: 'F', 3: 'M', 4: 'A', 5: 'MY',
        6: 'JN', 7: 'JL', 8: 'AG', 9: 'S',
        10: 'O', 11: 'N', 12: 'D'
    }
    mes_letra = meses_letras[mes_numero]
    dia_del_mes = fecha_actual.day
    numero_semana_mes = ((dia_del_mes - 1) // 7) + 1
    nombre_semana = f"Semana {fecha_actual.year}-{numero_semana_mes}{mes_letra}"

    # Obtener pedidos activos SOLO de la ruta indicada (excluyendo SUCURSALES)
    pedidos_activos = Pedido.query.join(Cliente).filter(
        Pedido.archivado == False,
        Cliente.ruta == ruta_nombre,
        Cliente.ruta != 'SUCURSALES'
    ).all()

    if not pedidos_activos:
        flash(f'No hay pedidos activos para archivar en la ruta "{ruta_nombre}"', 'warning')
        return redirect(url_for('ventas.dashboard'))

    total_archivados = 0
    for pedido in pedidos_activos:
        pedido.archivar(nombre_semana)
        total_archivados += 1

    db.session.commit()

    # Notificar via WebSocket
    socketio.emit('semana_cerrada', {
        'semana': nombre_semana,
        'ruta': ruta_nombre,
        'total_archivados': total_archivados,
        'mensaje': f'Ruta "{ruta_nombre}": {total_archivados} pedidos archivados en {nombre_semana}'
    }, namespace='/')

    flash(f'✅ Ruta "{ruta_nombre}" cerrada: {total_archivados} pedido(s) archivado(s) en "{nombre_semana}"', 'success')
    return redirect(url_for('ventas.dashboard'))


@ventas_bp.route('/historial-semanas')
@vendedor_requerido
def historial_semanas():
    """
    Muestra el historial de semanas cerradas.
    """
    from datetime import datetime
    
    # Obtener semanas únicas de pedidos archivados (solo los que tienen semana definida)
    semanas = db.session.query(
        Pedido.semana_archivado,
        db.func.count(Pedido.id).label('total_pedidos'),
        db.func.min(Pedido.fecha_archivado).label('fecha')
    ).filter(
        Pedido.archivado == True,
        Pedido.semana_archivado.isnot(None)
    ).group_by(
        Pedido.semana_archivado
    ).order_by(
        db.desc('fecha')
    ).all()
    
    return render_template(
        'ventas/historial_semanas.html',
        title='Historial de Semanas',
        semanas=semanas,
        now=datetime.utcnow()  # <--- AGREGAR ESTO
    )


@ventas_bp.route('/ver-semana/<string:semana>')
@vendedor_requerido
def ver_semana(semana):
    """
    Ver los pedidos de una semana archivada específica.
    """
    # Obtener pedidos de esa semana agrupados por ruta
    clientes_con_pedidos = Cliente.query.join(Pedido).filter(
        Pedido.semana_archivado == semana
    ).distinct().order_by(Cliente.ruta, Cliente.nombre).all()
    
    # Agrupar por ruta
    from collections import defaultdict
    clientes_por_ruta = defaultdict(list)
    for cliente in clientes_con_pedidos:
        clientes_por_ruta[cliente.ruta].append(cliente)
    
    clientes_por_ruta = dict(sorted(clientes_por_ruta.items()))
    
    return render_template(
        'ventas/ver_semana.html',
        title=f'Pedidos de {semana}',
        semana=semana,
        clientes_por_ruta=clientes_por_ruta,
        Pedido=Pedido
    )

@ventas_bp.route('/limpiar-pedidos-antiguos', methods=['POST'])
@vendedor_requerido
def limpiar_pedidos_antiguos():
    """
    Elimina pedidos archivados de más de 30 días.
    Esta acción la ejecuta manualmente el usuario.
    """
    from datetime import timedelta
    
    # Calcular fecha límite (hace 30 días)
    fecha_limite = datetime.utcnow() - timedelta(days=30)
    
    # Buscar pedidos archivados hace más de 30 días
    pedidos_antiguos = Pedido.query.filter(
        Pedido.archivado == True,
        Pedido.fecha_archivado < fecha_limite
    ).all()
    
    if not pedidos_antiguos:
        flash('No hay pedidos antiguos para eliminar (mayores a 30 días)', 'info')
        return redirect(url_for('ventas.historial_semanas'))
    
    # Contar por semana
    semanas_afectadas = {}
    for pedido in pedidos_antiguos:
        semana = pedido.semana_archivado or "Sin semana"
        if semana not in semanas_afectadas:
            semanas_afectadas[semana] = 0
        semanas_afectadas[semana] += 1
    
    total_eliminados = len(pedidos_antiguos)
    
    # Eliminar pedidos
    for pedido in pedidos_antiguos:
        db.session.delete(pedido)
    
    db.session.commit()
    
    # Crear mensaje detallado
    mensaje_detalle = f"Se eliminaron {total_eliminados} pedidos antiguos: "
    mensaje_detalle += ", ".join([f"{sem} ({cant})" for sem, cant in semanas_afectadas.items()])
    
    flash(f'✅ {mensaje_detalle}', 'success')
    return redirect(url_for('ventas.historial_semanas'))

@ventas_bp.route('/desarchivar-semana/<string:semana>', methods=['POST'])
@vendedor_requerido
def desarchivar_semana(semana):
    """
    Restaura todos los pedidos de una semana archivada, devolviéndolos al estado activo.
    Útil cuando se cerró la semana por error o se necesita recuperar los pedidos.
    """
    pedidos_archivados = Pedido.query.filter(
        Pedido.archivado == True,
        Pedido.semana_archivado == semana
    ).all()

    if not pedidos_archivados:
        flash(f'No se encontraron pedidos archivados en "{semana}"', 'warning')
        return redirect(url_for('ventas.historial_semanas'))

    total_restaurados = 0
    for pedido in pedidos_archivados:
        pedido.archivado = False
        pedido.fecha_archivado = None
        pedido.semana_archivado = None
        total_restaurados += 1

    db.session.commit()

    # Notificar via WebSocket
    socketio.emit('semana_desarchivada', {
        'semana': semana,
        'total_restaurados': total_restaurados,
        'mensaje': f'Se restauraron {total_restaurados} pedidos de "{semana}"'
    }, namespace='/')

    flash(f'✅ Se restauraron {total_restaurados} pedido(s) de "{semana}". Ya son visibles en el dashboard.', 'success')
    return redirect(url_for('ventas.dashboard'))


@ventas_bp.route('/api/cliente/<int:cliente_id>/info')
@vendedor_requerido
def api_cliente_info(cliente_id):
    """
    API: Obtener información básica de un cliente.
    """
    cliente = Cliente.query.get_or_404(cliente_id)
    
    return jsonify({
        'id': cliente.id,
        'nombre': cliente.nombre,
        'telefono': cliente.telefono,
        'direccion': cliente.direccion,
        'ruta': cliente.ruta
    })


@ventas_bp.route('/api/cliente/<int:cliente_id>/pedidos')
@vendedor_requerido
def api_cliente_pedidos(cliente_id):
    """
    API: Obtener los pedidos de un cliente.
    Todos los vendedores pueden ver todos los pedidos.
    """
    cliente = Cliente.query.get_or_404(cliente_id)
    
    pedidos = Pedido.query.filter_by(cliente_id=cliente_id).order_by(Pedido.fecha_creacion.desc()).all()
    
    return jsonify({
        'cliente': cliente.to_dict(),
        'pedidos': [p.to_dict() for p in pedidos]
    })


@ventas_bp.route('/api/productos')
@vendedor_requerido
def api_productos():
    """
    API: Obtener lista de productos disponibles para el selector de pedidos.
    """
    productos = Producto.query.filter_by(disponible=True).order_by(Producto.nombre).all()
    return jsonify({
        'productos': [p.to_dict() for p in productos]
    })


# La ruta /productos/nuevo fue eliminada de ventas.
# Los productos solo pueden ser creados por Administración.


@ventas_bp.route('/stock')
@vendedor_requerido
def stock():
    """
    Permite al usuario de ventas visualizar el stock de productos en fábrica.
    """
    # 1. Obtener todas las producciones históricas para filtrar el catálogo
    from app.models import ProduccionDiaria
    producciones_totales = db.session.query(
        ProduccionDiaria.producto_id,
        func.sum(ProduccionDiaria.cantidad).label('total_producido')
    ).group_by(ProduccionDiaria.producto_id).all()

    totales_dict = {r.producto_id: float(r.total_producido) for r in producciones_totales}

    # 2. Calcular límites de la semana actual (Lunes a Viernes)
    from datetime import date, timedelta
    today = date.today()
    monday = today - timedelta(days=today.weekday())
    friday = monday + timedelta(days=4)

    # 3. Obtener producciones de la semana actual (Lunes a Viernes)
    producciones_semanales = db.session.query(
        ProduccionDiaria.producto_id,
        func.sum(ProduccionDiaria.cantidad).label('total_semanal')
    ).filter(
        ProduccionDiaria.fecha_produccion >= monday,
        ProduccionDiaria.fecha_produccion <= friday
    ).group_by(ProduccionDiaria.producto_id).all()

    semanales_dict = {r.producto_id: float(r.total_semanal) for r in producciones_semanales}

    # Mostrar solo productos que tienen al menos un registro de producción (cargado/manipulado por la fábrica)
    productos = Producto.query.filter(Producto.id.in_(totales_dict.keys())).order_by(Producto.nombre).all()

    # Sincronizar en base de datos los productos vinculados con materias primas
    for p in productos:
        mp_vinc = p.get_materia_prima_vinculada()
        if mp_vinc and p.stock_actual != mp_vinc.stock_actual:
            p.stock_actual = mp_vinc.stock_actual
    try:
        db.session.commit()
    except Exception:
        db.session.rollback()

    return render_template(
        'fabrica/stock.html',
        title='Stock en Fábrica',
        productos=productos,
        semanales_dict=semanales_dict
    )


# ══════════════════════════════════════════════════════════
# MÓDULO DE BOLETAS — Solo visible para Ventas y Repartidor
# ══════════════════════════════════════════════════════════

@ventas_bp.route('/boletas')
@vendedor_o_gerente_requerido
def boletas():
    """
    Lista todos los clientes activos (no sucursales) agrupados por ruta,
    con el estado de su boleta activa del viaje y el saldo de cuenta corriente.
    Solo accesible por el usuario Vendedor o Gerente.
    """
    hoy = date.today()

    clientes = (
        Cliente.query
        .filter(Cliente.activo == True, Cliente.ruta != 'SUCURSALES')
        .order_by(Cliente.ruta, Cliente.nombre)
        .all()
    )

    # Para cada cliente, obtener boleta activa y saldo CC
    datos_clientes = []
    for cliente in clientes:
        # Boleta activa del viaje (es_cuenta_corriente == False)
        # Se mantiene como Boleta hoy hasta que Ventas cierre la ruta o el cliente
        boleta_hoy = (
            Boleta.query
            .filter(
                Boleta.cliente_id == cliente.id,
                Boleta.es_cuenta_corriente == False
            )
            .order_by(Boleta.fecha_creacion.desc())
            .first()
        )

        # Deuda pendiente (boletas de cualquier fecha con saldo sin cobrar)
        deuda_actual_agregada = db.session.query(
            func.sum(Boleta.saldo_pendiente)
        ).filter(
            Boleta.cliente_id == cliente.id,
            Boleta.estado.in_(['pendiente', 'parcial'])
        ).scalar()
        deuda_actual = float(deuda_actual_agregada) if deuda_actual_agregada else 0.0

        # Total cobrado en la sesión activa (procesado=False)
        pagos_sesion = db.session.query(
            func.sum(PagoBoleta.aplicado_boleta + PagoBoleta.aplicado_cc)
        ).filter(
            PagoBoleta.cliente_id == cliente.id,
            PagoBoleta.procesado == False
        ).scalar()
        cobrado_hoy = float(pagos_sesion) if pagos_sesion else 0.0

        # Monto de la boleta activa del viaje (0 si no hay boleta activa)
        monto_hoy = float(boleta_hoy.monto_boleta) if boleta_hoy else 0.0

        # Total a cobrar = lo que debe AHORA + lo que ya pagó en la sesión
        total_a_cobrar = deuda_actual + cobrado_hoy

        # Cuenta Corriente = todo lo que se debe que NO es la boleta activa del viaje
        saldo_cc = total_a_cobrar - monto_hoy
        if saldo_cc < 0:
            saldo_cc = 0.0

        # Último cobro registrado por el repartidor
        ultimo_cobro = (
            PagoBoleta.query
            .filter_by(cliente_id=cliente.id)
            .order_by(PagoBoleta.fecha_cobro.desc())
            .first()
        )
        ultimo_cobro_fecha = None
        if ultimo_cobro and ultimo_cobro.fecha_cobro:
            # Convertir de UTC a GMT-3 (Argentina)
            ultimo_cobro_fecha = ultimo_cobro.fecha_cobro - timedelta(hours=3)

        # Estado de control de transferencias activas del cliente
        pagos_transf_activos = PagoBoleta.query.filter(
            PagoBoleta.cliente_id == cliente.id,
            PagoBoleta.procesado == False,
            PagoBoleta.transferencia > 0
        ).all()
        tiene_transferencia_hoy = len(pagos_transf_activos) > 0
        transferencia_controlada = all(p.transferencia_controlada for p in pagos_transf_activos) if tiene_transferencia_hoy else True

        datos_clientes.append({
            'cliente': cliente,
            'boleta_hoy': boleta_hoy,
            'monto_hoy': monto_hoy,
            'saldo_cc': saldo_cc,
            'total_a_cobrar': total_a_cobrar,
            'cobrado_hoy': cobrado_hoy,
            'debe': deuda_actual,
            'ultimo_cobro': ultimo_cobro,
            'ultimo_cobro_fecha': ultimo_cobro_fecha,
            'tiene_transferencia_hoy': tiene_transferencia_hoy,
            'transferencia_controlada': transferencia_controlada,
        })

    # Agrupar por ruta, ordenadas alfabéticamente
    from collections import defaultdict
    datos_por_ruta = defaultdict(list)
    for d in datos_clientes:
        datos_por_ruta[d['cliente'].ruta].append(d)
    datos_por_ruta = dict(sorted(datos_por_ruta.items()))

    # Calcular resumen por ruta
    resumen_rutas = {}
    for ruta, datos in datos_por_ruta.items():
        resumen_rutas[ruta] = {
            'total_clientes': len(datos),
            'con_boleta': sum(1 for d in datos if d['boleta_hoy']),
            'sin_boleta': sum(1 for d in datos if not d['boleta_hoy']),
            'total_a_cobrar': sum(d['total_a_cobrar'] for d in datos),
            'total_debe': sum(d['debe'] for d in datos),
            'con_cc': sum(1 for d in datos if d['saldo_cc'] > 0),
            'transferencias_pendientes': sum(
                1 for d in datos if d['tiene_transferencia_hoy'] and not d['transferencia_controlada']
            ),
        }

    # Lista plana de nombres para autocompletado
    nombres_clientes = [d['cliente'].nombre for d in datos_clientes]

    # Totales globales de cobro de la sesión activa (procesado=False)
    totales_cobro = db.session.query(
        func.sum(PagoBoleta.efectivo).label('total_efectivo'),
        func.sum(PagoBoleta.transferencia).label('total_transferencia'),
        func.sum(PagoBoleta.cheque).label('total_cheque')
    ).filter(
        PagoBoleta.procesado == False
    ).first()

    total_efectivo = float(totales_cobro.total_efectivo) if totales_cobro and totales_cobro.total_efectivo else 0.0
    total_transferencia = float(totales_cobro.total_transferencia) if totales_cobro and totales_cobro.total_transferencia else 0.0
    total_cheque = float(totales_cobro.total_cheque) if totales_cobro and totales_cobro.total_cheque else 0.0

    return render_template(
        'ventas/boletas.html',
        title='Boletas y Cobros',
        datos_por_ruta=datos_por_ruta,
        resumen_rutas=resumen_rutas,
        nombres_clientes=nombres_clientes,
        total_clientes=len(datos_clientes),
        total_efectivo=total_efectivo,
        total_transferencia=total_transferencia,
        total_cheque=total_cheque,
        hoy=hoy
    )


@ventas_bp.route('/boletas/pdf-cuenta-corriente')
@vendedor_o_gerente_requerido
def pdf_cuenta_corriente():
    """
    Vista / Generador de PDF detallado de Cuentas Corrientes por ruta.
    Detalla para cada cliente con saldo en Cuenta Corriente todas las entregas
    anteriores pendientes o con pago parcial, montos originales, abonos y saldo actual.
    """
    from collections import defaultdict

    ahora_arg = datetime.utcnow() - timedelta(hours=3)
    hoy = ahora_arg.date()
    ruta_filtro = request.args.get('ruta', '').strip()
    auto_descargar = request.args.get('descargar', '0') == '1'

    clientes = (
        Cliente.query
        .filter(Cliente.activo == True, Cliente.ruta != 'SUCURSALES')
        .order_by(Cliente.ruta, Cliente.nombre)
        .all()
    )

    rutas_todas = sorted({c.ruta for c in clientes if c.ruta})
    clientes_ids = [c.id for c in clientes]

    # Traer todas las boletas pendientes o parciales de estos clientes en una sola consulta
    boletas_pendientes = []
    if clientes_ids:
        boletas_pendientes = (
            Boleta.query
            .filter(
                Boleta.cliente_id.in_(clientes_ids),
                Boleta.estado.in_(['pendiente', 'parcial'])
            )
            .order_by(Boleta.fecha_entrega.asc(), Boleta.id.asc())
            .all()
        )

    boletas_por_cliente = defaultdict(list)
    for b in boletas_pendientes:
        boletas_por_cliente[b.cliente_id].append(b)

    # Traer últimos cobros por cliente
    ultimos_cobros_por_cliente = {}
    if clientes_ids:
        todos_pagos = (
            PagoBoleta.query
            .filter(PagoBoleta.cliente_id.in_(clientes_ids))
            .order_by(PagoBoleta.fecha_cobro.desc(), PagoBoleta.id.desc())
            .all()
        )
        for p in todos_pagos:
            if p.cliente_id not in ultimos_cobros_por_cliente:
                ultimos_cobros_por_cliente[p.cliente_id] = p

    datos_cc_por_ruta = defaultdict(list)
    resumen_todas_rutas = {
        r: {'clientes_con_cc': 0, 'total_cc': 0.0, 'total_boletas_cc': 0}
        for r in rutas_todas
    }

    for cliente in clientes:
        b_lista = boletas_por_cliente.get(cliente.id, [])
        if not b_lista:
            continue

        # Identificar si existe una boleta activa del viaje (es_cuenta_corriente == False)
        no_cc = [b for b in b_lista if not b.es_cuenta_corriente]
        boleta_hoy = None
        if no_cc:
            boleta_hoy = sorted(
                no_cc,
                key=lambda x: (x.fecha_creacion or datetime.min, x.id),
                reverse=True
            )[0]

        # Las boletas de Cuenta Corriente son todas las pendientes/parciales excepto la activa del viaje
        boletas_cc = [
            b for b in b_lista
            if (boleta_hoy is None and b.es_cuenta_corriente) or (boleta_hoy is not None and b.id != boleta_hoy.id)
        ]

        detalle_entregas = []
        for b in boletas_cc:
            saldo_pend = float(b.saldo_pendiente or 0)
            if saldo_pend <= 0:
                continue
            monto_orig = float(b.monto_boleta or 0)
            abonado = max(0.0, monto_orig - saldo_pend)
            detalle_entregas.append({
                'id': b.id,
                'fecha_entrega': b.fecha_entrega,
                'descripcion': b.descripcion or 'Entrega anterior',
                'estado': b.estado,
                'monto_original': monto_orig,
                'monto_abonado': abonado,
                'saldo_pendiente': saldo_pend,
            })

        saldo_cc = sum(item['saldo_pendiente'] for item in detalle_entregas)
        if saldo_cc <= 0:
            continue

        monto_hoy_pendiente = float(boleta_hoy.saldo_pendiente or 0) if boleta_hoy else 0.0

        # Último cobro informativo
        ult_pago = ultimos_cobros_por_cliente.get(cliente.id)
        ultimo_cobro_info = None
        if ult_pago:
            fecha_local = (ult_pago.fecha_cobro - timedelta(hours=3)) if ult_pago.fecha_cobro else None
            metodos = []
            if ult_pago.efectivo and float(ult_pago.efectivo) > 0:
                metodos.append('Efectivo')
            if ult_pago.transferencia and float(ult_pago.transferencia) > 0:
                metodos.append('Transf.')
            if ult_pago.cheque and float(ult_pago.cheque) > 0:
                metodos.append('Cheque')
            ultimo_cobro_info = {
                'fecha': fecha_local,
                'monto': float(ult_pago.total_recibido or 0),
                'metodos': ' + '.join(metodos) if metodos else 'Cobro',
                'notas': ult_pago.notas
            }

        # Actualizar resumen global de la ruta (para los botones de filtro)
        r_nom = cliente.ruta
        if r_nom not in resumen_todas_rutas:
            resumen_todas_rutas[r_nom] = {'clientes_con_cc': 0, 'total_cc': 0.0, 'total_boletas_cc': 0}
        resumen_todas_rutas[r_nom]['clientes_con_cc'] += 1
        resumen_todas_rutas[r_nom]['total_cc'] += saldo_cc
        resumen_todas_rutas[r_nom]['total_boletas_cc'] += len(detalle_entregas)

        # Filtrar si se pidió una ruta específica
        if ruta_filtro and ruta_filtro.lower() != 'todas' and cliente.ruta != ruta_filtro:
            continue

        datos_cc_por_ruta[cliente.ruta].append({
            'cliente': cliente,
            'entregas_cc': detalle_entregas,
            'cantidad_entregas': len(detalle_entregas),
            'total_original_cc': sum(item['monto_original'] for item in detalle_entregas),
            'total_abonado_cc': sum(item['monto_abonado'] for item in detalle_entregas),
            'saldo_cc': saldo_cc,
            'boleta_hoy': boleta_hoy,
            'monto_hoy_pendiente': monto_hoy_pendiente,
            'total_general': saldo_cc + monto_hoy_pendiente,
            'ultimo_cobro': ultimo_cobro_info,
        })

    datos_cc_por_ruta = dict(sorted(datos_cc_por_ruta.items()))

    resumen_seleccion = {}
    for r, lista in datos_cc_por_ruta.items():
        resumen_seleccion[r] = {
            'cantidad_clientes': len(lista),
            'cantidad_entregas': sum(item['cantidad_entregas'] for item in lista),
            'total_original_cc': sum(item['total_original_cc'] for item in lista),
            'total_abonado_cc': sum(item['total_abonado_cc'] for item in lista),
            'total_saldo_cc': sum(item['saldo_cc'] for item in lista),
            'total_boleta_hoy': sum(item['monto_hoy_pendiente'] for item in lista),
            'total_general': sum(item['total_general'] for item in lista),
        }

    total_global_cc = sum(v['total_saldo_cc'] for v in resumen_seleccion.values())
    total_global_clientes = sum(v['cantidad_clientes'] for v in resumen_seleccion.values())
    total_global_entregas = sum(v['cantidad_entregas'] for v in resumen_seleccion.values())

    titulo_ruta = ruta_filtro if (ruta_filtro and ruta_filtro.lower() != 'todas') else 'Todas las Rutas'

    return render_template(
        'ventas/pdf_cuenta_corriente.html',
        title=f'PDF Cuentas Corrientes — {titulo_ruta}',
        datos_cc_por_ruta=datos_cc_por_ruta,
        resumen_seleccion=resumen_seleccion,
        resumen_todas_rutas=resumen_todas_rutas,
        rutas_todas=rutas_todas,
        ruta_filtro=ruta_filtro if (ruta_filtro and ruta_filtro.lower() != 'todas') else '',
        titulo_ruta=titulo_ruta,
        total_global_cc=total_global_cc,
        total_global_clientes=total_global_clientes,
        total_global_entregas=total_global_entregas,
        ahora_arg=ahora_arg,
        hoy=hoy,
        auto_descargar=auto_descargar
    )


@ventas_bp.route('/cliente/<int:cliente_id>/boleta', methods=['GET', 'POST'])
@vendedor_o_gerente_requerido
def gestionar_boleta(cliente_id):
    """
    Ver y gestionar la boleta activa del día/viaje de un cliente específico.
    Permite crear una boleta nueva o editar la activa si ya existe.
    También muestra el historial completo de cobros del repartidor.
    Solo accesible por el usuario Vendedor o Gerente.
    """
    cliente = Cliente.query.get_or_404(cliente_id)
    hoy = date.today()

    # Boleta activa del viaje (es_cuenta_corriente=False)
    boleta_hoy = (
        Boleta.query
        .filter(
            Boleta.cliente_id == cliente_id,
            Boleta.es_cuenta_corriente == False,
            Boleta.estado.in_(['pendiente', 'parcial'])
        )
        .order_by(Boleta.fecha_creacion.desc())
        .first()
    )

    # Cuenta corriente (boletas anteriores pendientes)
    query_cc = Boleta.query.filter(
        Boleta.cliente_id == cliente_id,
        Boleta.estado.in_(['pendiente', 'parcial'])
    )
    if boleta_hoy:
        query_cc = query_cc.filter(Boleta.id != boleta_hoy.id)
    else:
        query_cc = query_cc.filter(Boleta.es_cuenta_corriente == True)

    boletas_cc = query_cc.order_by(Boleta.fecha_entrega.asc(), Boleta.id.asc()).all()
    saldo_cc = sum(float(b.saldo_pendiente) for b in boletas_cc)

    # Historial de cobros del repartidor para este cliente
    historial_cobros = (
        PagoBoleta.query
        .filter_by(cliente_id=cliente_id)
        .order_by(PagoBoleta.fecha_cobro.desc())
        .limit(20)
        .all()
    )

    # Historial de boletas cobradas (para referencia)
    boletas_cobradas = (
        Boleta.query
        .filter(
            Boleta.cliente_id == cliente_id,
            Boleta.estado == 'cobrada'
        )
        .order_by(Boleta.fecha_entrega.desc())
        .limit(10)
        .all()
    )

    return render_template(
        'ventas/boleta_cliente.html',
        title=f'Boleta — {cliente.nombre}',
        cliente=cliente,
        boleta_hoy=boleta_hoy,
        boletas_cc=boletas_cc,
        saldo_cc=saldo_cc,
        historial_cobros=historial_cobros,
        boletas_cobradas=boletas_cobradas,
        hoy=hoy
    )


@ventas_bp.route('/cliente/<int:cliente_id>/movimientos')
@vendedor_o_gerente_requerido
def movimientos_cliente(cliente_id):
    """
    Historial cronológico completo de movimientos (cuenta corriente) de un cliente.
    Detalla cada débito (boleta/entrega), crédito (cobro/pago recibido) y el saldo resultante
    después de cada operación para un control estricto de caja y saldos.
    """
    cliente = Cliente.query.get_or_404(cliente_id)

    boletas = Boleta.query.filter_by(cliente_id=cliente.id).all()
    pagos = PagoBoleta.query.filter_by(cliente_id=cliente.id).all()

    movimientos_raw = []

    for b in boletas:
        hora_local = (b.fecha_creacion - timedelta(hours=3)).time() if b.fecha_creacion else datetime.min.time()
        fecha_dt = datetime.combine(b.fecha_entrega or date.today(), hora_local)

        creador_nombre = 'Sistema'
        if b.creado_por:
            creador_nombre = b.creado_por.nombre or b.creado_por.username

        movimientos_raw.append({
            'tipo': 'boleta',
            'id': b.id,
            'fecha': fecha_dt,
            'fecha_entrega': b.fecha_entrega,
            'comprobante': f'Boleta #{b.id}',
            'detalle': b.descripcion or 'Entrega de mercadería',
            'debito': Decimal(str(b.monto_boleta or 0)),
            'credito': Decimal('0.00'),
            'responsable': creador_nombre,
            'estado': b.estado,
            'saldo_pendiente_boleta': Decimal(str(b.saldo_pendiente or 0)),
            'es_cuenta_corriente': b.es_cuenta_corriente,
            'objeto': b
        })

    for p in pagos:
        fecha_dt = (p.fecha_cobro - timedelta(hours=3)) if p.fecha_cobro else (datetime.utcnow() - timedelta(hours=3))

        metodos = []
        if p.efectivo and p.efectivo > 0:
            metodos.append(f"Efectivo: ${float(p.efectivo):,.2f}")
        if p.transferencia and p.transferencia > 0:
            metodos.append(f"Transf.: ${float(p.transferencia):,.2f}")
        if p.cheque and p.cheque > 0:
            ch_str = f"Cheque: ${float(p.cheque):,.2f}"
            if p.fecha_cobro_cheque:
                ch_str += f" (Cobro: {p.fecha_cobro_cheque.strftime('%d/%m/%Y')})"
            metodos.append(ch_str)

        detalle_pago = " + ".join(metodos) if metodos else "Cobro registrado"
        if p.notas:
            detalle_pago += f" — {p.notas}"

        cobrador_nombre = 'Repartidor'
        if p.cobrado_por:
            cobrador_nombre = p.cobrado_por.nombre or p.cobrado_por.username

        movimientos_raw.append({
            'tipo': 'pago',
            'id': p.id,
            'fecha': fecha_dt,
            'fecha_entrega': fecha_dt.date(),
            'comprobante': f'Cobro #{p.id}',
            'detalle': detalle_pago,
            'debito': Decimal('0.00'),
            'credito': Decimal(str(p.total_recibido or 0)),
            'efectivo': Decimal(str(p.efectivo or 0)),
            'transferencia': Decimal(str(p.transferencia or 0)),
            'cheque': Decimal(str(p.cheque or 0)),
            'responsable': cobrador_nombre,
            'procesado': p.procesado,
            'cierre_ruta_id': p.cierre_ruta_id,
            'objeto': p
        })

    movimientos_cronologicos = sorted(
        movimientos_raw,
        key=lambda m: (m['fecha'], 0 if m['tipo'] == 'boleta' else 1, m['id'])
    )

    saldo_acumulado = Decimal('0.00')
    total_debito = Decimal('0.00')
    total_credito = Decimal('0.00')
    total_efectivo = Decimal('0.00')
    total_transferencia = Decimal('0.00')
    total_cheque = Decimal('0.00')

    for idx, m in enumerate(movimientos_cronologicos, 1):
        saldo_acumulado += (m['debito'] - m['credito'])
        m['nro'] = idx
        m['saldo'] = saldo_acumulado
        total_debito += m['debito']
        total_credito += m['credito']
        if m['tipo'] == 'pago':
            total_efectivo += m['efectivo']
            total_transferencia += m['transferencia']
            total_cheque += m['cheque']

    saldo_final = saldo_acumulado

    return render_template(
        'ventas/movimientos_cliente.html',
        title=f'Movimientos — {cliente.nombre}',
        cliente=cliente,
        movimientos=movimientos_cronologicos,
        total_debito=total_debito,
        total_credito=total_credito,
        saldo_final=saldo_final,
        total_efectivo=total_efectivo,
        total_transferencia=total_transferencia,
        total_cheque=total_cheque,
        hoy=date.today()
    )


@ventas_bp.route('/cliente/<int:cliente_id>/boleta/guardar', methods=['POST'])
@vendedor_o_gerente_requerido
def guardar_boleta(cliente_id):
    """
    Crear o actualizar la boleta activa del día/viaje para un cliente.
    Si ya existe una boleta pendiente/parcial activa (es_cuenta_corriente=False), la actualiza.
    Si no existe, crea una nueva con es_cuenta_corriente=False.
    Solo accesible por el usuario Vendedor o Gerente.
    """
    cliente = Cliente.query.get_or_404(cliente_id)
    hoy = date.today()

    monto_str = request.form.get('monto_boleta', '0').strip().replace(',', '.')
    descripcion = request.form.get('descripcion', '').strip() or None

    try:
        monto = float(monto_str)
        if monto < 0:
            raise ValueError('El monto no puede ser negativo.')
    except (ValueError, TypeError):
        flash('El monto ingresado no es válido.', 'danger')
        return redirect(url_for('ventas.gestionar_boleta', cliente_id=cliente_id))

    # Buscar boleta activa del viaje (no cerrada en CC)
    boleta = (
        Boleta.query
        .filter(
            Boleta.cliente_id == cliente_id,
            Boleta.es_cuenta_corriente == False,
            Boleta.estado.in_(['pendiente', 'parcial'])
        )
        .order_by(Boleta.fecha_creacion.desc())
        .first()
    )

    if boleta:
        # Actualizar boleta existente (respetando pagos parciales si los hubiera)
        cobrado_previo = float(boleta.total_cobrado())
        boleta.monto_boleta = monto
        boleta.saldo_pendiente = max(0.0, monto - cobrado_previo)
        if boleta.saldo_pendiente == 0 and monto > 0:
            boleta.estado = 'cobrada'
        elif cobrado_previo > 0:
            boleta.estado = 'parcial'
        else:
            boleta.estado = 'pendiente'
        boleta.descripcion = descripcion
        boleta.fecha_actualizacion = datetime.utcnow()
        accion = 'actualizada'
    else:
        # Crear boleta nueva activa para este viaje
        boleta = Boleta(
            cliente_id=cliente_id,
            fecha_entrega=hoy,
            monto_boleta=monto,
            saldo_pendiente=monto,
            descripcion=descripcion,
            estado='pendiente',
            es_cuenta_corriente=False,
            creado_por_id=current_user.id
        )
        db.session.add(boleta)
        accion = 'creada'

    try:
        db.session.commit()
        flash(f'Boleta {accion} correctamente para {cliente.nombre}: ${monto:.2f}', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Error al guardar la boleta: {str(e)}', 'danger')

    return redirect(url_for('ventas.gestionar_boleta', cliente_id=cliente_id))


@ventas_bp.route('/cliente/<int:cliente_id>/boleta/saldo_inicial', methods=['POST'])
@vendedor_o_gerente_requerido
def cargar_saldo_inicial(cliente_id):
    """
    Carga una boleta directamente en la cuenta corriente del cliente
    (es_cuenta_corriente=True) como saldo inicial / deuda anterior.
    """
    cliente = Cliente.query.get_or_404(cliente_id)
    
    monto_str = request.form.get('monto_inicial', '0').strip().replace(',', '.')
    descripcion = request.form.get('descripcion', 'Saldo inicial / Deuda anterior').strip()
    if not descripcion:
        descripcion = 'Saldo inicial / Deuda anterior'
        
    try:
        monto = float(monto_str)
        if monto <= 0:
            raise ValueError('El monto debe ser mayor a cero.')
    except (ValueError, TypeError):
        flash('El monto ingresado no es válido.', 'danger')
        return redirect(url_for('ventas.gestionar_boleta', cliente_id=cliente_id))
        
    # Creamos la boleta con fecha de ayer y marcada explícitamente como Cuenta Corriente
    ayer = date.today() - timedelta(days=1)
    
    boleta = Boleta(
        cliente_id=cliente_id,
        fecha_entrega=ayer,
        monto_boleta=monto,
        saldo_pendiente=monto,
        descripcion=descripcion,
        estado='pendiente',
        es_cuenta_corriente=True,
        creado_por_id=current_user.id
    )
    db.session.add(boleta)
    
    try:
        db.session.commit()
        flash(f'Saldo inicial de ${monto:.2f} cargado correctamente a la cuenta corriente.', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Error al cargar el saldo inicial: {str(e)}', 'danger')
        
    return redirect(url_for('ventas.gestionar_boleta', cliente_id=cliente_id))


@ventas_bp.route('/boleta/<int:boleta_id>/pasar_a_boleta_dia', methods=['POST'])
@vendedor_o_gerente_requerido
def pasar_a_boleta_dia(boleta_id):
    """
    Permite a Ventas o Gerencia pasar una boleta que estaba en Cuenta Corriente
    para que figure nuevamente como la Boleta del Día / Viaje actual (es_cuenta_corriente=False).
    """
    boleta = Boleta.query.get_or_404(boleta_id)
    cliente_id = boleta.cliente_id

    try:
        # Si había otra boleta activa como boleta del día, pasarla a CC para que solo quede esta activa
        Boleta.query.filter(
            Boleta.cliente_id == cliente_id,
            Boleta.id != boleta.id,
            Boleta.es_cuenta_corriente == False
        ).update({'es_cuenta_corriente': True}, synchronize_session=False)

        boleta.es_cuenta_corriente = False
        boleta.fecha_actualizacion = datetime.utcnow()
        db.session.commit()
        flash(
            f'La boleta del {boleta.fecha_entrega.strftime("%d/%m/%Y")} '
            f'(${float(boleta.saldo_pendiente):,.2f}) ahora figura como Boleta del Día.',
            'success'
        )
    except Exception as e:
        db.session.rollback()
        flash(f'Error al cambiar estado de la boleta: {str(e)}', 'danger')

    return redirect(url_for('ventas.gestionar_boleta', cliente_id=cliente_id))


# ─────────────────────────────────────────────────────────
# SECCIÓN: ACCIONES EXCLUSIVAS DE GERENCIA EN BOLETAS Y CC
# ─────────────────────────────────────────────────────────

@ventas_bp.route('/cliente/<int:cliente_id>/pago_gerente', methods=['POST'])
@gerente_requerido
def registrar_pago_gerente(cliente_id):
    """
    Permite exclusivamente al Gerente registrar un cobro o pago para el cliente.
    Aplica primero a la boleta activa del día/viaje y el remanente a la cuenta corriente.
    """
    cliente = Cliente.query.get_or_404(cliente_id)

    def parse_decimal(field_name, default=Decimal('0')):
        raw = request.form.get(field_name, '').strip().replace(',', '.')
        if not raw:
            return default
        try:
            val = Decimal(raw)
            return val if val >= 0 else default
        except (InvalidOperation, ValueError):
            return default

    efectivo = parse_decimal('efectivo')
    transferencia = parse_decimal('transferencia')
    cheque_monto = parse_decimal('cheque')
    fecha_cheque_str = request.form.get('fecha_cobro_cheque', '').strip()
    notas = request.form.get('notas', '').strip() or None

    fecha_cobro_cheque = None
    if cheque_monto > 0 and fecha_cheque_str:
        try:
            fecha_cobro_cheque = datetime.strptime(fecha_cheque_str, '%Y-%m-%d').date()
        except ValueError:
            flash('La fecha de cobro del cheque no es válida.', 'danger')
            return redirect(url_for('ventas.gestionar_boleta', cliente_id=cliente_id))

    total_recibido = efectivo + transferencia + cheque_monto
    if total_recibido <= 0:
        flash('El total recibido debe ser mayor a $0.', 'warning')
        return redirect(url_for('ventas.gestionar_boleta', cliente_id=cliente_id))

    # Boleta activa del viaje
    boleta_actual = (
        Boleta.query
        .filter(
            Boleta.cliente_id == cliente_id,
            Boleta.es_cuenta_corriente == False,
            Boleta.estado.in_(['pendiente', 'parcial'])
        )
        .order_by(Boleta.fecha_creacion.desc())
        .first()
    )

    # Boletas de CC pendientes (más antiguas primero)
    query_cc = Boleta.query.filter(
        Boleta.cliente_id == cliente_id,
        Boleta.estado.in_(['pendiente', 'parcial'])
    )
    if boleta_actual:
        query_cc = query_cc.filter(Boleta.id != boleta_actual.id)
    else:
        query_cc = query_cc.filter(Boleta.es_cuenta_corriente == True)

    boletas_cc = query_cc.order_by(Boleta.fecha_entrega.asc(), Boleta.id.asc()).all()

    remanente = total_recibido
    aplicado_boleta = Decimal('0')
    aplicado_cc = Decimal('0')

    # 1. Aplicar a boleta actual
    if boleta_actual and remanente > 0:
        saldo = Decimal(str(boleta_actual.saldo_pendiente))
        a_aplicar = min(remanente, saldo)
        boleta_actual.saldo_pendiente = saldo - a_aplicar
        boleta_actual.estado = 'cobrada' if boleta_actual.saldo_pendiente == 0 else 'parcial'
        boleta_actual.fecha_actualizacion = datetime.utcnow()
        aplicado_boleta = a_aplicar
        remanente -= a_aplicar

    # 2. Aplicar a CC (más antigua a más nueva)
    for b in boletas_cc:
        if remanente <= 0:
            break
        saldo = Decimal(str(b.saldo_pendiente))
        a_aplicar = min(remanente, saldo)
        b.saldo_pendiente = saldo - a_aplicar
        b.estado = 'cobrada' if b.saldo_pendiente == 0 else 'parcial'
        b.fecha_actualizacion = datetime.utcnow()
        aplicado_cc += a_aplicar
        remanente -= a_aplicar

    saldo_favor = remanente
    boleta_ref_id = boleta_actual.id if boleta_actual else (boletas_cc[0].id if boletas_cc else None)

    pago = PagoBoleta(
        boleta_id=boleta_ref_id,
        cliente_id=cliente_id,
        efectivo=efectivo,
        transferencia=transferencia,
        cheque=cheque_monto,
        fecha_cobro_cheque=fecha_cobro_cheque,
        total_recibido=total_recibido,
        aplicado_boleta=aplicado_boleta,
        aplicado_cc=aplicado_cc,
        saldo_favor=saldo_favor,
        cobrado_por_id=current_user.id,
        notas=notas,
        transferencia_controlada=True
    )
    db.session.add(pago)

    try:
        db.session.commit()
        flash(f'✅ Pago de ${float(total_recibido):,.2f} registrado correctamente por Gerencia.', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Error al registrar el pago: {str(e)}', 'danger')

    return redirect(url_for('ventas.gestionar_boleta', cliente_id=cliente_id))


@ventas_bp.route('/boleta/<int:boleta_id>/editar_cc', methods=['POST'])
@gerente_requerido
def editar_boleta_cc(boleta_id):
    """
    Permite al Gerente modificar directamente los datos de una boleta de Cuenta Corriente
    (monto, saldo pendiente, estado, descripción, fecha) por errores o devoluciones.
    """
    boleta = Boleta.query.get_or_404(boleta_id)
    cliente_id = boleta.cliente_id

    try:
        monto_str = request.form.get('monto_boleta', '').strip().replace(',', '.')
        saldo_str = request.form.get('saldo_pendiente', '').strip().replace(',', '.')
        descripcion = request.form.get('descripcion', '').strip() or None
        fecha_str = request.form.get('fecha_entrega', '').strip()

        if monto_str:
            monto = float(monto_str)
            if monto < 0:
                raise ValueError('El monto original no puede ser negativo.')
            boleta.monto_boleta = monto

        if saldo_str:
            saldo = float(saldo_str)
            if saldo < 0:
                raise ValueError('El saldo pendiente no puede ser negativo.')
            boleta.saldo_pendiente = saldo
            if saldo == 0:
                boleta.estado = 'cobrada'
            elif saldo < float(boleta.monto_boleta):
                boleta.estado = 'parcial'
            else:
                boleta.estado = 'pendiente'

        if fecha_str:
            boleta.fecha_entrega = datetime.strptime(fecha_str, '%Y-%m-%d').date()

        boleta.descripcion = descripcion
        boleta.fecha_actualizacion = datetime.utcnow()

        db.session.commit()
        flash(f'Boleta de Cuenta Corriente ({boleta.fecha_entrega.strftime("%d/%m/%Y")}) modificada correctamente.', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Error al modificar la boleta: {str(e)}', 'danger')

    return redirect(url_for('ventas.gestionar_boleta', cliente_id=cliente_id))


@ventas_bp.route('/boleta/<int:boleta_id>/eliminar_cc', methods=['POST'])
@gerente_requerido
def eliminar_boleta_cc(boleta_id):
    """
    Permite al Gerente eliminar una boleta de Cuenta Corriente (por error de carga o anulación).
    """
    boleta = Boleta.query.get_or_404(boleta_id)
    cliente_id = boleta.cliente_id

    try:
        # Desvincular cualquier pago que referenciara directamente esta boleta
        PagoBoleta.query.filter_by(boleta_id=boleta.id).update({'boleta_id': None})
        db.session.delete(boleta)
        db.session.commit()
        flash(f'Boleta eliminada correctamente de Cuenta Corriente.', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Error al eliminar la boleta: {str(e)}', 'danger')

    return redirect(url_for('ventas.gestionar_boleta', cliente_id=cliente_id))


@ventas_bp.route('/pago/<int:pago_id>/anular_gerente', methods=['POST'])
@gerente_requerido
def anular_pago_gerente(pago_id):
    """
    Permite al Gerente anular/revertir un cobro registrado erróneamente,
    restableciendo los saldos pendientes en la boleta del día y/o cuenta corriente.
    """
    pago = PagoBoleta.query.get_or_404(pago_id)
    cliente_id = pago.cliente_id

    try:
        # Revertir lo aplicado a la boleta del día
        remanente_boleta = Decimal(str(pago.aplicado_boleta or 0))
        if remanente_boleta > 0 and pago.boleta_id:
            b_ref = Boleta.query.get(pago.boleta_id)
            if b_ref:
                b_ref.saldo_pendiente = Decimal(str(b_ref.saldo_pendiente)) + remanente_boleta
                b_ref.estado = 'pendiente' if b_ref.saldo_pendiente >= b_ref.monto_boleta else 'parcial'
                b_ref.fecha_actualizacion = datetime.utcnow()

        # Revertir lo aplicado a cuenta corriente
        remanente_cc = Decimal(str(pago.aplicado_cc or 0))
        if remanente_cc > 0:
            boletas_cc = (
                Boleta.query
                .filter(
                    Boleta.cliente_id == cliente_id,
                    Boleta.es_cuenta_corriente == True,
                    Boleta.estado.in_(['pendiente', 'parcial', 'cobrada'])
                )
                .order_by(Boleta.fecha_entrega.desc(), Boleta.id.desc())
                .all()
            )
            for b in boletas_cc:
                if remanente_cc <= 0:
                    break
                pagado = Decimal(str(b.monto_boleta)) - Decimal(str(b.saldo_pendiente))
                if pagado > 0:
                    a_rev = min(remanente_cc, pagado)
                    b.saldo_pendiente = Decimal(str(b.saldo_pendiente)) + a_rev
                    b.estado = 'pendiente' if b.saldo_pendiente >= b.monto_boleta else 'parcial'
                    b.fecha_actualizacion = datetime.utcnow()
                    remanente_cc -= a_rev

        total_recibido = float(pago.total_recibido or 0)
        db.session.delete(pago)
        db.session.commit()
        flash(f'Cobro de ${total_recibido:,.2f} anulado correctamente y saldos restablecidos.', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Error al anular el cobro: {str(e)}', 'danger')

    return redirect(url_for('ventas.gestionar_boleta', cliente_id=cliente_id))


@ventas_bp.route('/boleta/<int:boleta_id>/anular', methods=['POST'])
@vendedor_o_gerente_requerido
def anular_boleta(boleta_id):
    """
    Anula (elimina) una boleta pendiente del día.
    Solo se puede anular si todavía no tiene pagos registrados.
    """
    boleta = Boleta.query.get_or_404(boleta_id)

    # Solo se puede anular si es del cliente correcto y no tiene pagos
    if boleta.pagos.count() > 0:
        flash('No se puede anular una boleta que ya tiene pagos registrados.', 'danger')
        return redirect(url_for('ventas.gestionar_boleta', cliente_id=boleta.cliente_id))

    cliente_id = boleta.cliente_id
    db.session.delete(boleta)
    try:
        db.session.commit()
        flash('Boleta anulada correctamente.', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Error al anular: {str(e)}', 'danger')

    return redirect(url_for('ventas.gestionar_boleta', cliente_id=cliente_id))


@ventas_bp.route('/cliente/<int:cliente_id>/resetear_dia', methods=['POST'])
@gerente_requerido
def resetear_cliente_dia(cliente_id):
    """
    Cierra la sesión activa del cliente.
    1. Captura snapshot de billetera por repartidor (CierreRuta) ANTES de archivar.
    2. Marca la boleta activa como es_cuenta_corriente=True → deja de aparecer como 'Boleta hoy'
       y conserva su fecha_entrega original. El saldo pendiente queda como Cuenta Corriente automáticamente.
    3. Marca todos sus pagos activos como procesado=True (archivados) →
       el resumen del repartidor se resetea a $0.
    """
    from app.models.cierre_ruta import CierreRuta
    from collections import defaultdict
    import uuid

    cliente = Cliente.query.get_or_404(cliente_id)
    ruta_nombre = cliente.ruta or 'Sin ruta'
    lote_cierre = uuid.uuid4().hex[:12]

    # ── SNAPSHOT: capturar pagos activos de este cliente ──
    pagos_activos = PagoBoleta.query.filter(
        PagoBoleta.cliente_id == cliente_id,
        PagoBoleta.procesado == False
    ).all()

    # Verificar que todas las transferencias activas del cliente hayan sido controladas por el Gerente
    transferencias_sin_controlar = [
        p for p in pagos_activos
        if float(p.transferencia or 0) > 0 and not p.transferencia_controlada
    ]
    if transferencias_sin_controlar:
        flash(
            f'No se puede cerrar el día para {cliente.nombre}: faltan controlar pagos por transferencia. '
            f'Por favor verificá y marcá el check en el resumen del repartidor.',
            'danger'
        )
        return redirect(url_for('ventas.boletas'))

    # Agrupar cobros por repartidor
    cobros_por_rep = defaultdict(list)
    for p in pagos_activos:
        cobros_por_rep[p.cobrado_por_id].append(p)

    # Construir cierres — uno por repartidor encontrado con cobros
    for rep_id, pagos_rep in cobros_por_rep.items():
        total_efectivo = sum(float(p.efectivo) for p in pagos_rep)
        total_transf = sum(float(p.transferencia) for p in pagos_rep)
        total_cheque = sum(float(p.cheque) for p in pagos_rep)

        cierre = CierreRuta(
            ruta=ruta_nombre,
            tipo_cierre='cliente_individual',
            lote_cierre=lote_cierre,
            repartidor_id=rep_id,
            cerrado_por_id=current_user.id,
            total_efectivo=total_efectivo,
            total_transferencia=total_transf,
            total_cheque=total_cheque,
            total_gastos=0.0,
            neto_efectivo=total_efectivo,
            cantidad_cobros=len(pagos_rep),
            cantidad_gastos=0,
        )
        db.session.add(cierre)
        db.session.flush()

        # Vincular cada pago al cierre y archivar
        for p in pagos_rep:
            p.cierre_ruta_id = cierre.id
            p.procesado = True

    # 1. Pasar boletas activas del cliente a Cuenta Corriente (conservando su fecha real)
    Boleta.query.filter(
        Boleta.cliente_id == cliente_id,
        Boleta.es_cuenta_corriente == False
    ).update({'es_cuenta_corriente': True}, synchronize_session=False)

    db.session.commit()

    flash(f'El día para {cliente.nombre} ha sido cerrado. Saldo pendiente pasado a Cuenta Corriente.', 'success')
    return redirect(url_for('ventas.boletas'))


@ventas_bp.route('/ruta/<ruta_nombre>/resetear_dia', methods=['POST'])
@gerente_requerido
def resetear_ruta_dia(ruta_nombre):
    """
    Cierra la sesión activa para todos los clientes de una ruta.
    1. Captura snapshot de billetera por repartidor (CierreRuta) vinculando cobros y gastos.
    2. Marca todas las boletas activas de la ruta como es_cuenta_corriente=True → dejan de aparecer
       como 'Boleta hoy' y su saldo pendiente queda automáticamente en Cuenta Corriente.
    3. Marca todos los pagos y gastos activos involucrados como procesado=True con su cierre_ruta_id.
    """
    from app.models.gasto_repartidor import GastoRepartidor
    from app.models.cierre_ruta import CierreRuta
    import uuid

    lote_cierre = uuid.uuid4().hex[:12]

    # 1. Obtener todos los clientes activos de esta ruta
    clientes_ruta = Cliente.query.filter(
        Cliente.ruta == ruta_nombre,
        Cliente.activo == True
    ).all()

    if not clientes_ruta:
        flash(f'No se encontraron clientes activos en la ruta {ruta_nombre}.', 'warning')
        return redirect(url_for('ventas.boletas'))

    clientes_ids = [c.id for c in clientes_ruta]

    # 2. Cobros activos de los clientes de esta ruta
    pagos_activos = PagoBoleta.query.filter(
        PagoBoleta.cliente_id.in_(clientes_ids),
        PagoBoleta.procesado == False
    ).all()

    # Verificar que todas las transferencias activas de la ruta hayan sido controladas por el Gerente
    transferencias_sin_controlar = [
        p for p in pagos_activos
        if float(p.transferencia or 0) > 0 and not p.transferencia_controlada
    ]
    if transferencias_sin_controlar:
        nombres_pendientes = sorted({
            p.cliente.nombre if p.cliente else f'Cliente #{p.cliente_id}'
            for p in transferencias_sin_controlar
        })
        lista_clientes = ', '.join(nombres_pendientes)
        flash(
            f'No se puede cerrar la ruta {ruta_nombre}: faltan controlar transferencias ({lista_clientes}). '
            f'Por favor verificá y completá todos los checks de transferencia en el resumen del repartidor.',
            'danger'
        )
        return redirect(url_for('ventas.boletas'))

    # 3. Gastos activos de esta ruta
    gastos_ruta_activos = GastoRepartidor.query.filter(
        GastoRepartidor.procesado == False,
        GastoRepartidor.ruta == ruta_nombre
    ).all()

    # Verificar si al cerrar esta ruta ya no quedan pagos activos en el sistema
    otros_pagos_pendientes = PagoBoleta.query.filter(
        PagoBoleta.cliente_id.notin_(clientes_ids),
        PagoBoleta.procesado == False
    ).count()

    # Si no quedan pagos en otras rutas, incluir también los gastos que quedaron sin ruta o de otras rutas
    gastos_adicionales = []
    if otros_pagos_pendientes == 0:
        gastos_adicionales = GastoRepartidor.query.filter(
            GastoRepartidor.procesado == False,
            (GastoRepartidor.ruta != ruta_nombre) | (GastoRepartidor.ruta == None)
        ).all()

    todos_los_gastos = gastos_ruta_activos + gastos_adicionales

    # 4. Todos los repartidores involucrados (los que cobraron O tuvieron gastos en esta ruta)
    repartidores_ids = set(p.cobrado_por_id for p in pagos_activos) | set(g.repartidor_id for g in todos_los_gastos)

    # 5. Construir un CierreRuta por cada repartidor involucrado
    for rep_id in repartidores_ids:
        pagos_rep = [p for p in pagos_activos if p.cobrado_por_id == rep_id]
        gastos_rep = [g for g in todos_los_gastos if g.repartidor_id == rep_id]

        total_efectivo = sum(float(p.efectivo) for p in pagos_rep)
        total_transf = sum(float(p.transferencia) for p in pagos_rep)
        total_cheque = sum(float(p.cheque) for p in pagos_rep)
        total_gastos = sum(float(g.monto) for g in gastos_rep)
        neto = total_efectivo - total_gastos

        cierre = CierreRuta(
            ruta=ruta_nombre,
            tipo_cierre='ruta_completa',
            lote_cierre=lote_cierre,
            repartidor_id=rep_id,
            cerrado_por_id=current_user.id,
            total_efectivo=total_efectivo,
            total_transferencia=total_transf,
            total_cheque=total_cheque,
            total_gastos=total_gastos,
            neto_efectivo=neto,
            cantidad_cobros=len(pagos_rep),
            cantidad_gastos=len(gastos_rep),
        )
        db.session.add(cierre)
        db.session.flush()

        # Vincular y archivar pagos
        for p in pagos_rep:
            p.cierre_ruta_id = cierre.id
            p.procesado = True

        # Vincular y archivar gastos
        for g in gastos_rep:
            g.cierre_ruta_id = cierre.id
            g.procesado = True

    # 6. Pasar todas las boletas activas de la ruta a Cuenta Corriente (conservando su fecha real)
    boletas_movidas = Boleta.query.filter(
        Boleta.cliente_id.in_(clientes_ids),
        Boleta.es_cuenta_corriente == False
    ).update({'es_cuenta_corriente': True}, synchronize_session=False)

    db.session.commit()

    flash(
        f'Ruta {ruta_nombre} cerrada correctamente. '
        f'{boletas_movidas} boleta(s) pasaron a Cuenta Corriente. '
        f'{len(pagos_activos)} cobro(s) y {len(todos_los_gastos)} gasto(s) archivado(s).',
        'success'
    )
    return redirect(url_for('ventas.boletas'))

@ventas_bp.route('/historial_gastos')
@vendedor_o_gerente_requerido
def historial_gastos():
    """
    Muestra el historial de gastos archivados/procesados de todos los repartidores.
    Agrupados por fecha.
    """
    from collections import defaultdict
    from app.models.gasto_repartidor import GastoRepartidor
    
    gastos_procesados = GastoRepartidor.query.filter_by(
        procesado=True
    ).order_by(GastoRepartidor.fecha.desc(), GastoRepartidor.fecha_creacion.desc()).all()
    
    gastos_agrupados = defaultdict(list)
    for g in gastos_procesados:
        gastos_agrupados[g.fecha].append(g)
        
    return render_template(
        'ventas/historial_gastos.html',
        gastos_agrupados=gastos_agrupados,
        title='Historial de Gastos'
    )


# ─────────────────────────────────────────────
#  REPORTE DE VENTAS POR PRODUCTO
# ─────────────────────────────────────────────

@ventas_bp.route('/reporte-producto', methods=['GET'])
@login_required
@vendedor_o_gerente_requerido
def reporte_producto():
    """
    Muestra un reporte de litros vendidos por producto en un rango de fechas.
    Solo considera pedidos con estado 'completado'.
    """
    # Parámetros del formulario
    producto_filtro = request.args.get('producto', '').strip()
    fecha_desde_str = request.args.get('fecha_desde', '')
    fecha_hasta_str = request.args.get('fecha_hasta', '')

    # Parsear fechas
    fecha_desde = None
    fecha_hasta = None
    try:
        if fecha_desde_str:
            fecha_desde = datetime.strptime(fecha_desde_str, '%Y-%m-%d')
        if fecha_hasta_str:
            fecha_hasta = datetime.strptime(fecha_hasta_str, '%Y-%m-%d').replace(
                hour=23, minute=59, second=59
            )
    except ValueError:
        flash('Las fechas ingresadas no son válidas.', 'danger')

    # Construir query base: solo completados (activos y archivados)
    query = Pedido.query.filter(Pedido.estado == 'completado')

    if producto_filtro:
        query = query.filter(Pedido.producto_nombre.ilike(f'%{producto_filtro}%'))
    if fecha_desde:
        query = query.filter(Pedido.fecha_completado >= fecha_desde)
    if fecha_hasta:
        query = query.filter(Pedido.fecha_completado <= fecha_hasta)

    pedidos = query.order_by(Pedido.fecha_completado.desc()).all()

    # Agrupar totales por nombre de producto
    totales_por_producto = {}
    for p in pedidos:
        nombre = p.producto_nombre.upper()
        if nombre not in totales_por_producto:
            totales_por_producto[nombre] = {
                'litros': 0.0,
                'cantidad_pedidos': 0,
                'unidad': p.unidad or 'litros'
            }
        totales_por_producto[nombre]['litros'] += float(p.cantidad or 0)
        totales_por_producto[nombre]['cantidad_pedidos'] += 1

    # Ordenar por mayor cantidad
    totales_ordenados = sorted(
        totales_por_producto.items(),
        key=lambda x: x[1]['litros'],
        reverse=True
    )

    total_general = sum(float(p.cantidad or 0) for p in pedidos)

    # Lista de productos disponibles para el autocomplete
    productos_disponibles = Producto.query.filter_by(disponible=True).order_by(Producto.nombre).all()

    return render_template(
        'ventas/reporte_producto.html',
        pedidos=pedidos,
        totales_ordenados=totales_ordenados,
        total_general=total_general,
        producto_filtro=producto_filtro,
        fecha_desde_str=fecha_desde_str,
        fecha_hasta_str=fecha_hasta_str,
        productos_disponibles=productos_disponibles,
        hay_resultados=len(pedidos) > 0,
        se_busco=(bool(producto_filtro) or bool(fecha_desde_str) or bool(fecha_hasta_str))
    )
