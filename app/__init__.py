# -*- coding: utf-8 -*-
"""
Inicializacion de la aplicacion Flask.
Aqui se configuran todas las extensiones y se registran las rutas.
"""

from flask import Flask
from flask_sqlalchemy import SQLAlchemy
from flask_login import LoginManager
from flask_migrate import Migrate
from flask_socketio import SocketIO
from config import config

# Inicializar extensiones (sin asignar a la app todavia)
db = SQLAlchemy()
login_manager = LoginManager()
migrate = Migrate()
socketio = SocketIO(cors_allowed_origins="*")  # Permitir WebSocket desde cualquier origen

def create_app(config_name='development'):
    """
    Factory para crear la aplicacion Flask.
    
    Args:
        config_name: Tipo de configuracion ('development' o 'production')
    
    Returns:
        app: Aplicacion Flask configurada
    """
    
    # Crear instancia de Flask
    app = Flask(__name__)
    
    # Cargar configuracion
    app.config.from_object(config[config_name])
    
    # Inicializar extensiones con la app
    db.init_app(app)
    login_manager.init_app(app)
    migrate.init_app(app, db)
    socketio.init_app(app)
    
    # Configuracion de Flask-Login
    login_manager.login_view = 'auth.login'  # Ruta para login
    login_manager.login_message = 'Por favor inicia sesion para acceder.'
    login_manager.login_message_category = 'warning'
    
    # Registrar Blueprints (rutas)
    # Los importamos aqui para evitar importaciones circulares
    from app.routes.auth import auth_bp
    from app.routes.ventas import ventas_bp
    from app.routes.fabrica import fabrica_bp
    from app.routes.sucursal import sucursal_bp
    from app.routes.administracion import administracion_bp
    from app.routes.repartidor import repartidor_bp
    from app.routes.gerente import gerente_bp
    from app.routes.pedidos_web import pedidos_web_bp
    
    app.register_blueprint(auth_bp, url_prefix='/auth')
    app.register_blueprint(ventas_bp, url_prefix='/ventas')
    app.register_blueprint(fabrica_bp, url_prefix='/fabrica')
    app.register_blueprint(sucursal_bp, url_prefix='/sucursal')
    app.register_blueprint(administracion_bp, url_prefix='/administracion')
    app.register_blueprint(repartidor_bp, url_prefix='/repartidor')
    app.register_blueprint(gerente_bp, url_prefix='/gerente')
    app.register_blueprint(pedidos_web_bp)  # API /api/pedidos-web y panel /ventas/pedidos-web
    
    # Ruta principal (redirecciona segun el rol del usuario)
    from flask import redirect, url_for
    from flask_login import current_user
    
    @app.route('/')
    def index():
        """Ruta de inicio - redirige segun el usuario"""
        if current_user.is_authenticated:
            if current_user.rol == 'vendedor':
                return redirect(url_for('ventas.dashboard'))
            elif current_user.rol == 'operario':
                return redirect(url_for('fabrica.dashboard'))
            elif current_user.rol == 'sucursal':
                return redirect(url_for('sucursal.dashboard'))
            elif current_user.rol == 'administracion':
                return redirect(url_for('administracion.dashboard'))
            elif current_user.rol == 'repartidor':
                return redirect(url_for('repartidor.dashboard'))
            elif current_user.rol == 'gerente':
                return redirect(url_for('gerente.dashboard'))
        return redirect(url_for('auth.login'))
    
    # Manejador de errores 404
    @app.errorhandler(404)
    def page_not_found(e):
        return {'error': 'Pagina no encontrada'}, 404
    
    # Manejador de errores 500
    @app.errorhandler(500)
    def internal_server_error(e):
        return {'error': 'Error interno del servidor'}, 500
    
    # Crear tablas si no existen (solo en desarrollo)
    with app.app_context():
        # Importar todos los modelos para que SQLAlchemy los registre antes del create_all
        from app.models.materia_prima import MateriaPrima          # noqa
        from app.models.formulacion_producto import FormulacionProducto  # noqa
        from app.models.movimiento_materia_prima import MovimientoMateriaPrima  # noqa
        from app.models.formulacion_materia_prima import FormulacionMateriaPrima  # noqa
        from app.models.cierre_ruta import CierreRuta              # noqa
        from app.models.personal import Personal, RegistroAsistencia  # noqa
        from app.models.pedido_web import PedidoWeb, PedidoWebItem  # noqa  (pedidos de la tienda online)
        from app.models.ingreso_manual import IngresoManual  # noqa  (ingresos cargados por Gerencia)
        from app.models.envase import Envase, MovimientoEnvase  # noqa  (stock de envases)
        db.create_all()
        
        # Migraciones automáticas de base de datos para producción (PostgreSQL) y local (SQLite)
        from sqlalchemy import text, inspect
        from datetime import datetime, timedelta
        
        # 1. Agregar columna 'destinatario'
        try:
            db.session.execute(text("ALTER TABLE pedidos ADD COLUMN IF NOT EXISTS destinatario VARCHAR(30) DEFAULT 'fabrica' NOT NULL"))
            db.session.commit()
        except Exception as e_dest:
            db.session.rollback()
            print(f"Migración: columna 'destinatario' ya existe o no se pudo agregar: {e_dest}")
            
        # 2. Agregar columna 'despachado'
        try:
            db.session.execute(text("ALTER TABLE pedidos ADD COLUMN IF NOT EXISTS despachado BOOLEAN DEFAULT FALSE NOT NULL"))
            db.session.commit()
        except Exception as e_desp:
            db.session.rollback()
            print(f"Migración: columna 'despachado' ya existe o no se pudo agregar: {e_desp}")
            
        # 3. Crear índice para 'destinatario'
        try:
            db.session.execute(text("CREATE INDEX IF NOT EXISTS idx_pedidos_destinatario ON pedidos(destinatario)"))
            db.session.commit()
        except Exception as e_idx:
            db.session.rollback()
            print(f"Migración: índice 'idx_pedidos_destinatario' no se pudo crear: {e_idx}")

        # 4. Agregar columna 'recibido_conforme'
        try:
            db.session.execute(text("ALTER TABLE pedidos ADD COLUMN IF NOT EXISTS recibido_conforme BOOLEAN DEFAULT FALSE NOT NULL"))
            db.session.commit()
        except Exception as e_recibido:
            db.session.rollback()
            print(f"Migración: columna 'recibido_conforme' ya existe o no se pudo agregar: {e_recibido}")

        # 5. Agregar columna 'grupo_alternativa' en formulaciones_producto
        try:
            db.session.execute(text("ALTER TABLE formulaciones_producto ADD COLUMN IF NOT EXISTS grupo_alternativa INTEGER"))
            db.session.commit()
        except Exception as e_grupo:
            db.session.rollback()
            print(f"Migración: columna 'grupo_alternativa' ya existe o no se pudo agregar: {e_grupo}")

        # 6. Agregar columna 'producto_id' en materias_primas
        try:
            db.session.execute(text("ALTER TABLE materias_primas ADD COLUMN IF NOT EXISTS producto_id INTEGER REFERENCES productos(id)"))
            db.session.commit()
        except Exception as e_pid:
            db.session.rollback()
            try:
                db.session.execute(text("ALTER TABLE materias_primas ADD COLUMN producto_id INTEGER REFERENCES productos(id)"))
                db.session.commit()
            except Exception:
                db.session.rollback()

        # 8. Agregar columna 'ajuste_pendiente' en pedidos
        try:
            db.session.execute(text("ALTER TABLE pedidos ADD COLUMN IF NOT EXISTS ajuste_pendiente BOOLEAN DEFAULT FALSE NOT NULL"))
            db.session.commit()
        except Exception as e_ajuste_pend:
            db.session.rollback()
            try:
                db.session.execute(text("ALTER TABLE pedidos ADD COLUMN ajuste_pendiente BOOLEAN DEFAULT FALSE NOT NULL"))
                db.session.commit()
            except Exception:
                db.session.rollback()

        # 9. Agregar columna 'cantidad_propuesta' en pedidos
        try:
            db.session.execute(text("ALTER TABLE pedidos ADD COLUMN IF NOT EXISTS cantidad_propuesta NUMERIC(10,2)"))
            db.session.commit()
        except Exception as e_cant_prop:
            db.session.rollback()
            try:
                db.session.execute(text("ALTER TABLE pedidos ADD COLUMN cantidad_propuesta NUMERIC(10,2)"))
                db.session.commit()
            except Exception:
                db.session.rollback()

        # 10. Agregar columna 'ajuste_nota_fabrica' en pedidos
        try:
            db.session.execute(text("ALTER TABLE pedidos ADD COLUMN IF NOT EXISTS ajuste_nota_fabrica TEXT"))
            db.session.commit()
        except Exception as e_nota_fab:
            db.session.rollback()
            try:
                db.session.execute(text("ALTER TABLE pedidos ADD COLUMN ajuste_nota_fabrica TEXT"))
                db.session.commit()
            except Exception:
                db.session.rollback()

        # 11. Agregar columnas 'stock_anterior' y 'stock_resultante' en movimientos_materia_prima
        try:
            db.session.execute(text("ALTER TABLE movimientos_materia_prima ADD COLUMN IF NOT EXISTS stock_anterior NUMERIC(10,3)"))
            db.session.commit()
        except Exception as e_sa:
            db.session.rollback()
            try:
                db.session.execute(text("ALTER TABLE movimientos_materia_prima ADD COLUMN stock_anterior NUMERIC(10,3)"))
                db.session.commit()
            except Exception:
                db.session.rollback()

        try:
            db.session.execute(text("ALTER TABLE movimientos_materia_prima ADD COLUMN IF NOT EXISTS stock_resultante NUMERIC(10,3)"))
            db.session.commit()
        except Exception as e_sr:
            db.session.rollback()
            try:
                db.session.execute(text("ALTER TABLE movimientos_materia_prima ADD COLUMN stock_resultante NUMERIC(10,3)"))
                db.session.commit()
            except Exception:
                db.session.rollback()

        # 12. Backfill inicial para movimientos existentes sin stock_resultante
        try:
            mps = MateriaPrima.query.all()
            for mp_obj in mps:
                movs = MovimientoMateriaPrima.query.filter_by(materia_prima_id=mp_obj.id).order_by(
                    MovimientoMateriaPrima.fecha_creacion.desc(), MovimientoMateriaPrima.id.desc()
                ).all()
                if movs and any(m.stock_resultante is None for m in movs):
                    cur = float(mp_obj.stock_actual or 0)
                    for m in movs:
                        if m.stock_resultante is not None:
                            cur = float(m.stock_anterior) if m.stock_anterior is not None else float(m.stock_resultante)
                            continue
                        cant = float(m.cantidad or 0)
                        m.stock_resultante = cur
                        if m.tipo == 'ingreso':
                            prev = cur - cant
                        elif m.tipo in ('egreso_produccion', 'egreso'):
                            prev = cur + cant
                        elif m.tipo in ('ajuste', 'reajuste'):
                            if '+' in (m.descripcion or ''):
                                prev = cur - cant
                            else:
                                prev = cur + cant
                        else:
                            prev = cur + cant
                        m.stock_anterior = prev
                        cur = prev
            db.session.commit()
        except Exception as e_bf:
            db.session.rollback()

        # 13. Agregar columna 'lote_cierre' en cierres_ruta
        try:
            db.session.execute(text("ALTER TABLE cierres_ruta ADD COLUMN IF NOT EXISTS lote_cierre VARCHAR(36)"))
            db.session.commit()
        except Exception as e_lc:
            db.session.rollback()
            try:
                db.session.execute(text("ALTER TABLE cierres_ruta ADD COLUMN lote_cierre VARCHAR(36)"))
                db.session.commit()
            except Exception:
                db.session.rollback()

        # 14. Agregar columna 'cierre_ruta_id' en pagos_boleta
        try:
            db.session.execute(text("ALTER TABLE pagos_boleta ADD COLUMN IF NOT EXISTS cierre_ruta_id INTEGER REFERENCES cierres_ruta(id)"))
            db.session.commit()
        except Exception as e_pc:
            db.session.rollback()
            try:
                db.session.execute(text("ALTER TABLE pagos_boleta ADD COLUMN cierre_ruta_id INTEGER REFERENCES cierres_ruta(id)"))
                db.session.commit()
            except Exception:
                db.session.rollback()

        # 15. Agregar columna 'cierre_ruta_id' en gastos_repartidor
        try:
            db.session.execute(text("ALTER TABLE gastos_repartidor ADD COLUMN IF NOT EXISTS cierre_ruta_id INTEGER REFERENCES cierres_ruta(id)"))
            db.session.commit()
        except Exception as e_gc:
            db.session.rollback()
            try:
                db.session.execute(text("ALTER TABLE gastos_repartidor ADD COLUMN cierre_ruta_id INTEGER REFERENCES cierres_ruta(id)"))
                db.session.commit()
            except Exception:
                db.session.rollback()

        # 16. Agregar columna 'es_cuenta_corriente' en boletas y clasificar histórico
        try:
            cols_boletas = [c['name'] for c in inspect(db.engine).get_columns('boletas')]
            nueva_col_cc = 'es_cuenta_corriente' not in cols_boletas
            if nueva_col_cc:
                try:
                    db.session.execute(text("ALTER TABLE boletas ADD COLUMN IF NOT EXISTS es_cuenta_corriente BOOLEAN DEFAULT FALSE NOT NULL"))
                    db.session.commit()
                except Exception:
                    db.session.rollback()
                    db.session.execute(text("ALTER TABLE boletas ADD COLUMN es_cuenta_corriente BOOLEAN DEFAULT FALSE NOT NULL"))
                    db.session.commit()

                # Clasificación inicial de boletas existentes:
                # - Boletas de hace 2 o más días: son Cuenta Corriente (es_cuenta_corriente=True)
                # - Boletas de ayer: si se cargaron como Saldo Inicial o si su ruta ya se cerró después de crearse,
                #   son Cuenta Corriente. Si fueron cargadas ayer como Boleta del Día para el reparto de hoy,
                #   quedan como Boleta Actual (es_cuenta_corriente=False).
                from app.models.boleta import Boleta
                hoy_arg = (datetime.utcnow() - timedelta(hours=3)).date()
                ayer_arg = hoy_arg - timedelta(days=1)

                boletas_antiguas = Boleta.query.filter(Boleta.fecha_entrega < hoy_arg).all()
                for b in boletas_antiguas:
                    if b.fecha_entrega < ayer_arg:
                        b.es_cuenta_corriente = True
                    else:
                        # fecha_entrega == ayer_arg
                        fecha_creacion_arg = (b.fecha_creacion - timedelta(hours=3)).date() if b.fecha_creacion else ayer_arg
                        es_saldo_inicial = (
                            fecha_creacion_arg > b.fecha_entrega
                            or (b.descripcion and 'saldo inicial' in b.descripcion.lower())
                            or (b.descripcion and 'deuda anterior' in b.descripcion.lower())
                        )
                        ruta_cli = b.cliente.ruta if b.cliente else None
                        cierre_posterior = False
                        if ruta_cli and b.fecha_creacion:
                            cierre_posterior = CierreRuta.query.filter(
                                CierreRuta.ruta == ruta_cli,
                                CierreRuta.fecha_cierre > b.fecha_creacion
                            ).count() > 0

                        if es_saldo_inicial or cierre_posterior:
                            b.es_cuenta_corriente = True
                        else:
                            b.es_cuenta_corriente = False
                db.session.commit()
        except Exception as e_bcc:
            db.session.rollback()
            print(f"Migración es_cuenta_corriente en boletas: {e_bcc}")

        # 17. Agregar columna 'transferencia_controlada' en pagos_boleta
        try:
            cols_pagos = [c['name'] for c in inspect(db.engine).get_columns('pagos_boleta')]
            if 'transferencia_controlada' not in cols_pagos:
                try:
                    db.session.execute(text("ALTER TABLE pagos_boleta ADD COLUMN IF NOT EXISTS transferencia_controlada BOOLEAN DEFAULT FALSE NOT NULL"))
                    db.session.commit()
                except Exception:
                    db.session.rollback()
                    db.session.execute(text("ALTER TABLE pagos_boleta ADD COLUMN transferencia_controlada BOOLEAN DEFAULT FALSE NOT NULL"))
                    db.session.commit()
                # Marcar como controladas las transferencias de rutas que ya fueron cerradas históricamente
                from app.models.boleta import PagoBoleta
                PagoBoleta.query.filter(
                    PagoBoleta.procesado == True,
                    PagoBoleta.transferencia > 0
                ).update({'transferencia_controlada': True}, synchronize_session=False)
                db.session.commit()
        except Exception as e_tc:
            db.session.rollback()
            print(f"Migración transferencia_controlada en pagos_boleta: {e_tc}")

        # 7. Auto-vincular materias primas con productos de mismo nombre y sincronizar stocks idénticos
        try:
            from app.models.producto import Producto
            from sqlalchemy import func
            mps = MateriaPrima.query.all()
            for mp_item in mps:
                prod_match = mp_item.get_producto_vinculado()
                if prod_match:
                    if mp_item.producto_id is None:
                        mp_item.producto_id = prod_match.id
                    # Sincronizar el stock del Producto con el stock real de la Materia Prima
                    prod_match.stock_actual = mp_item.stock_actual
            db.session.commit()
        except Exception as e_vinc:
            db.session.rollback()
            print(f"Auto-vinculación y sincronización inicial de stocks: {e_vinc}")


        # 18. Agregar columna 'notas_administracion' en pedidos
        try:
            cols_pedidos = [c['name'] for c in inspect(db.engine).get_columns('pedidos')]
            if 'notas_administracion' not in cols_pedidos:
                try:
                    db.session.execute(text("ALTER TABLE pedidos ADD COLUMN IF NOT EXISTS notas_administracion TEXT"))
                    db.session.commit()
                except Exception:
                    db.session.rollback()
                    db.session.execute(text("ALTER TABLE pedidos ADD COLUMN notas_administracion TEXT"))
                    db.session.commit()
        except Exception as e_na:
            db.session.rollback()
            print(f"Migración notas_administracion en pedidos: {e_na}")

        # Limpieza: pedidos archivados no deben conservar notificaciones sin leer
        try:
            db.session.execute(text(
                "UPDATE pedidos SET visto_por_vendedor = TRUE, visto_por_fabrica = TRUE, "
                "esperando_contestacion = FALSE "
                "WHERE archivado = TRUE AND (visto_por_vendedor = FALSE OR visto_por_fabrica = FALSE "
                "OR esperando_contestacion = TRUE)"
            ))
            db.session.commit()
        except Exception as e_notif:
            db.session.rollback()
            print(f"Limpieza de notificaciones archivadas: {e_notif}")

        # 20. Agregar columna 'monto' en pedidos (monto de cada línea, lo carga VENTAS)
        try:
            cols_pedidos = [c['name'] for c in inspect(db.engine).get_columns('pedidos')]
            if 'monto' not in cols_pedidos:
                db.session.execute(text("ALTER TABLE pedidos ADD COLUMN monto NUMERIC(12, 2)"))
                db.session.commit()
        except Exception as e_monto:
            db.session.rollback()
            print(f"Migración monto en pedidos: {e_monto}")

        # 24. Pedidos: precio por litro (el monto se calcula con él)
        try:
            if 'precio_litro' not in [c['name'] for c in inspect(db.engine).get_columns('pedidos')]:
                db.session.execute(text("ALTER TABLE pedidos ADD COLUMN precio_litro NUMERIC(12, 2)"))
            db.session.commit()
        except Exception as e_pl:
            db.session.rollback()
            print(f"Migración precio_litro en pedidos: {e_pl}")

        # 22. Pedidos: lo descontado del stock (litros y envases) para poder devolverlo
        try:
            cols_ped = [c['name'] for c in inspect(db.engine).get_columns('pedidos')]
            for col, tipo in [('stock_descontado', 'BOOLEAN'),
                              ('litros_descontados', 'NUMERIC(12, 4)'),
                              ('stock_producto_id', 'INTEGER'),
                              ('envase_descontado_id', 'INTEGER'),
                              ('envases_descontados', 'INTEGER')]:
                if col not in cols_ped:
                    db.session.execute(text(f"ALTER TABLE pedidos ADD COLUMN {col} {tipo}"))
            db.session.commit()
        except Exception as e_ped_stock:
            db.session.rollback()
            print(f"Migración stock descontado en pedidos: {e_ped_stock}")

        # 23. Envases: crear las presentaciones que falten (stock en 0, "sin contar")
        try:
            from app.models.envase import Envase, ENVASES_BASE
            existentes = {e.presentacion for e in Envase.query.all()}
            for orden, (pres, nombre, retornable) in enumerate(ENVASES_BASE):
                if pres not in existentes:
                    db.session.add(Envase(presentacion=pres, nombre=nombre, orden=orden, retornable=retornable))
            db.session.commit()
        except Exception as e_env:
            db.session.rollback()
            print(f"Alta de envases: {e_env}")

        # 21. Pedidos web: precio por litro y filas agregadas por VENTAS
        try:
            cols_pwi = [c['name'] for c in inspect(db.engine).get_columns('pedidos_web_items')]
            for col, tipo in [('precio_litro', 'NUMERIC(12, 2)'),
                              ('agregado_por_ventas', 'BOOLEAN DEFAULT FALSE NOT NULL'),
                              ('item_origen_id', 'INTEGER')]:
                if col not in cols_pwi:
                    db.session.execute(text(f"ALTER TABLE pedidos_web_items ADD COLUMN {col} {tipo}"))
            db.session.commit()
        except Exception as e_pwi:
            db.session.rollback()
            print(f"Migración pedidos_web_items: {e_pwi}")

        # 19. Crear tabla gastos_generales si no existe
        try:
            from app.models.gasto_general import GastoGeneral
            tables = inspect(db.engine).get_table_names()
            if 'gastos_generales' not in tables:
                GastoGeneral.__table__.create(db.engine)
        except Exception as e_gg:
            db.session.rollback()
            print(f"Migración tabla gastos_generales: {e_gg}")

    # ── Filtros Jinja2 personalizados ──
    def formato_peso(value, decimales=2):
        """Formatea un número con punto como separador de miles y coma para decimales.
        Ejemplo: 1234567.89 → '1.234.567,89'
        """
        try:
            value = float(value)
        except (TypeError, ValueError):
            return value
        # Formatear con los decimales solicitados usando locale-style manual
        formatted = f"{value:,.{decimales}f}"          # '1,234,567.89' (anglosajón)
        formatted = formatted.replace(',', 'X')        # '1X234X567.89'
        formatted = formatted.replace('.', ',')        # '1X234X567,89'
        formatted = formatted.replace('X', '.')        # '1.234.567,89'
        return formatted

    def formato_horas(minutos):
        """Formatea minutos con signo a formato horas y minutos.
        Ej: 90 -> '+1h 30m', -45 -> '-45m', 0 -> '0m'
        """
        if minutos is None:
            return '0m'
        try:
            m = int(minutos)
        except (ValueError, TypeError):
            return str(minutos)
        signo = '+' if m > 0 else ('-' if m < 0 else '')
        abs_m = abs(m)
        h = abs_m // 60
        r = abs_m % 60
        if h > 0 and r > 0:
            return f"{signo}{h}h {r:02d}m"
        elif h > 0:
            return f"{signo}{h}h 00m"
        elif r > 0:
            return f"{signo}{r}m"
        else:
            return "0m"

    app.jinja_env.filters['formato_peso'] = formato_peso
    app.jinja_env.filters['formato_horas'] = formato_horas

    return app


# Funcion para cargar usuario (requerida por Flask-Login)
from app.models.usuario import Usuario

@login_manager.user_loader
def load_user(user_id):
    """
    Carga un usuario desde la base de datos.
    Flask-Login usa esto para mantener la sesion.
    """
    return Usuario.query.get(int(user_id))
