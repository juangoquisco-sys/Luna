from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest


PROJECT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_DIR))

import app.main as main


class PcUserMapTests(unittest.TestCase):
    def test_build_user_pc_map_uses_activity_history_when_agent_has_no_user_lists(self):
        merged_lan = [
            {
                "ip": "172.16.10.103",
                "equipo": "PC 172.16.10.103",
                "agente": "no instalado/no reporta",
                "actividad_actual": "",
                "programa_activo": "",
                "ultimo_reporte": "",
                "usuario_activo": "Sin agente",
                "usuarios_activos_lista": "",
                "usuarios_inactivos_lista": "",
                "cuentas_locales_activas_lista": "",
                "cuentas_locales_inactivas_lista": "",
            }
        ]
        activity = [
            {
                "equipo": "PC 172.16.10.103",
                "usuario_pc": "gonzalo",
                "accion": "modified",
                "proyecto": "Puente Norte",
                "ruta_archivo": r"C:\Trabajo\plano.dwg",
                "event_at": "2026-04-11 08:00:00",
            }
        ]

        result = main.build_user_pc_map(merged_lan, activity)

        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["usuario"], "gonzalo")
        self.assertEqual(result[0]["sesion"], "historial")
        self.assertEqual(result[0]["origen_usuario"], "historial de actividad")
        self.assertEqual(result[0]["usuarios_en_pc"], 1)

    def test_build_pc_user_summary_includes_local_accounts_in_user_list(self):
        merged_lan = [
            {
                "ip": "172.16.10.105",
                "equipo": "PC 172.16.10.105",
                "agente": "activo",
                "actividad_actual": "explorer: Asistente de acoplamiento",
                "programa_activo": "explorer",
                "ultimo_reporte": "2026-04-11 08:05:00",
                "usuario_activo": "gerencia",
                "usuarios_activos_lista": "gerencia",
                "usuarios_inactivos_lista": "gonzalo",
                "cuentas_locales_activas_lista": "proyectos",
                "cuentas_locales_inactivas_lista": "temporal",
            }
        ]

        user_map_rows = main.build_user_pc_map(merged_lan, [])
        result = main.build_pc_user_summary(merged_lan, user_map_rows)

        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["usuarios_en_pc"], 4)
        self.assertEqual(result[0]["usuarios_activos"], 1)
        self.assertEqual(result[0]["usuarios_inactivos"], 3)
        self.assertEqual(
            result[0]["usuarios_lista"],
            "gerencia, gonzalo, proyectos, temporal",
        )


class BackgroundJobCleanupTests(unittest.TestCase):
    def test_reconcile_stale_background_jobs_marks_dead_workers_as_error(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
            db_path = Path(tmp_dir) / "luna_ia.db"
            conn = sqlite3.connect(db_path)
            conn.execute(
                """
                CREATE TABLE sesiones (
                    id TEXT PRIMARY KEY,
                    estado TEXT NOT NULL,
                    fecha_fin TEXT,
                    estado_texto TEXT NOT NULL DEFAULT '',
                    worker_pid INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            conn.execute(
                """
                INSERT INTO sesiones (id, estado, fecha_fin, estado_texto, worker_pid)
                VALUES ('job_zombie', 'procesando', '', 'Comparando seccion 1/3', 999999)
                """
            )
            conn.execute(
                """
                INSERT INTO sesiones (id, estado, fecha_fin, estado_texto, worker_pid)
                VALUES ('job_done', 'completado', '2026-04-11T10:00:00', 'Completado', 0)
                """
            )
            conn.commit()
            conn.close()

            original_wa = main._wa
            original_flag = main._IA_DISPONIBLE

            class DummyWa:
                DB_PATH = db_path

            try:
                main._wa = DummyWa()
                main._IA_DISPONIBLE = True
                updated = main.reconcile_stale_background_jobs()
            finally:
                main._wa = original_wa
                main._IA_DISPONIBLE = original_flag

            self.assertEqual(updated, 1)

            conn = sqlite3.connect(db_path)
            row = conn.execute(
                "SELECT estado, fecha_fin, estado_texto FROM sesiones WHERE id='job_zombie'"
            ).fetchone()
            conn.close()

            self.assertEqual(row[0], "error")
            self.assertTrue(row[1])
            self.assertEqual(row[2], "Comparando seccion 1/3")


if __name__ == "__main__":
    unittest.main()
