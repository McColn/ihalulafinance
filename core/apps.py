from django.apps import AppConfig


class CoreConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "core"

    def ready(self):
        # Translated labels are lazy strings; Excel files need plain text.
        try:
            from django.utils.functional import Promise
            from openpyxl.cell.cell import Cell
        except ImportError:  # pragma: no cover
            return
        original = Cell._bind_value

        def bind_value(cell, value):
            return original(cell, str(value) if isinstance(value, Promise) else value)

        Cell._bind_value = bind_value
