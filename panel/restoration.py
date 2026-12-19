"""Mantiene los servicios parados mientras se aplica o se revierte un backup."""
import backup
import service
from i18n import tr


class RestoreError(Exception):
    pass


def restore(staged, *, services, previous_dir, sources, before_apply, required=(), keep_stopped=()):
    """services: los que se paran si existen. required: los que tienen que existir (el ASB): si el gestor
    de servicios no los conoce, no se pueden parar de forma segura y no se toca nada. keep_stopped: los que
    se paran pero no se vuelven a arrancar al terminar (el atomic_xmr detenido a mano desde Estado)."""
    logs, stopped = [], []
    error = None
    try:
        for name in dict.fromkeys(services):
            if service.managed(name):
                service.set_running(name, False)
                stopped.append(name)
            elif name in required:
                raise RestoreError(tr("panelcfg.srv.rs_servicio", nombre=name))
        before_apply()
        backup.apply(staged["man"], staged["root"], sources["asb_home"], sources["auth_file"],
                     sources["panel_dir"], sources["wallets_dir"], sources["simplex_dir"],
                     previous_dir, logs.append, config_file=sources["config_file"])
    except backup.RollbackError:
        raise  # Los datos pueden estar incompletos. Los servicios siguen parados.
    except Exception as exc:
        error = exc

    restart_errors = []
    for name in reversed(stopped):
        if name in keep_stopped:
            continue
        try:
            service.set_running(name, True)
        except Exception as exc:
            restart_errors.append(f"{name}: {exc}")
    warning = tr("panelcfg.srv.rs_no_arrancaron", lista=", ".join(restart_errors)) if restart_errors else ""
    if error is not None:
        message = tr("panelcfg.srv.rs_incompleta", error=error)
        if warning:
            message += ". " + warning
        raise RestoreError(message) from error
    return logs, warning
