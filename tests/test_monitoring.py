from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


PROJECT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_DIR))

from luna.monitoring import (
    build_managed_computer_key,
    detect_snapshot_changes,
    describe_gateway_network,
    merge_mikrotik_api_inventory,
    merge_mikrotik_api_networks,
    merge_lan_computers_with_agents,
    parse_smbclient_ls_documents,
    parse_net_view_servers,
    parse_net_view_shares,
    scan_network_source,
)


class ScanNetworkSourceTests(unittest.TestCase):
    def test_scan_network_source_reads_supported_documents_only(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            project_dir = root / "Proyecto_A"
            deep_dir = project_dir / "subnivel" / "mas"
            deep_dir.mkdir(parents=True)

            (project_dir / "estructura.dwg").write_text("dwg", encoding="utf-8")
            (project_dir / "memoria.docx").write_text("docx", encoding="utf-8")
            (project_dir / "notas.txt").write_text("txt", encoding="utf-8")
            (deep_dir / "demasiado_profundo.pdf").write_text("pdf", encoding="utf-8")

            documents = scan_network_source(str(root), max_depth=1)
            paths = {Path(document["ruta"]).name for document in documents}

            self.assertEqual(paths, {"estructura.dwg", "memoria.docx", "notas.txt"})
            self.assertTrue(all(document["proyecto"] == "Proyecto_A" for document in documents))

    def test_scan_network_source_reads_unc_path_with_smbclient(self):
        smb_output = r"""
  .                                   D        0  Sat Apr 11 10:00:00 2026
  ..                                  D        0  Sat Apr 11 10:00:00 2026
  Informe final.pdf                   A     2048  Sat Apr 11 10:00:00 2026
  notas.txt                           A      100  Sat Apr 11 10:00:00 2026
\Proyecto_A\
  memoria.docx                        A     4096  Sat Apr 11 10:00:00 2026
\Proyecto_A\profundo\
  plano.dwg                           A     8192  Sat Apr 11 10:00:00 2026
"""
        with patch("luna.monitoring._command_exists", return_value=True), patch(
            "luna.monitoring._run_command", return_value=smb_output
        ):
            documents = scan_network_source(r"\\172.16.10.177\ADM", max_depth=1)

        self.assertEqual(
            {document["ruta"] for document in documents},
            {
                r"\\172.16.10.177\ADM\Informe final.pdf",
                r"\\172.16.10.177\ADM\notas.txt",
                r"\\172.16.10.177\ADM\Proyecto_A\memoria.docx",
            },
        )
        self.assertTrue(all(document["metadata"]["origen"] == "smbclient" for document in documents))

    def test_parse_smbclient_ls_documents_keeps_supported_files_only(self):
        smb_output = r"""
\ADM\
  plano.dwg                           A      123  Sat Apr 11 10:00:00 2026
  temporal.tmp                        A      456  Sat Apr 11 10:00:00 2026
"""
        documents = parse_smbclient_ls_documents(smb_output, "172.16.10.177", "ADM", max_depth=1)

        self.assertEqual(len(documents), 1)
        self.assertEqual(documents[0]["nombre_archivo"], "plano.dwg")


class DetectSnapshotChangesTests(unittest.TestCase):
    def test_detect_snapshot_changes_reports_created_modified_and_deleted(self):
        previous_snapshot = {
            r"c:\proyectos\a.dwg": {"ruta": r"C:\proyectos\a.dwg", "fingerprint": "v1"},
            r"c:\proyectos\b.pdf": {"ruta": r"C:\proyectos\b.pdf", "fingerprint": "v1"},
        }
        current_snapshot = {
            r"c:\proyectos\a.dwg": {"ruta": r"C:\proyectos\a.dwg", "fingerprint": "v2"},
            r"c:\proyectos\c.docx": {"ruta": r"C:\proyectos\c.docx", "fingerprint": "v1"},
        }

        changes = detect_snapshot_changes(previous_snapshot, current_snapshot)
        normalized = {(change["accion"], change["ruta"]) for change in changes}

        self.assertEqual(
            normalized,
            {
                ("modified", r"C:\proyectos\a.dwg"),
                ("deleted", r"C:\proyectos\b.pdf"),
                ("created", r"C:\proyectos\c.docx"),
            },
        )


class NetViewParserTests(unittest.TestCase):
    def test_parse_net_view_servers_extracts_visible_hosts(self):
        sample = """
Servidor de Microsoft Windows

-------------------------------------------------------------------------------
\\\\PC-ARQ-01
\\\\SERVER-FILES
El comando se ha completado correctamente.
"""

        self.assertEqual(parse_net_view_servers(sample), ["PC-ARQ-01", "SERVER-FILES"])

    def test_parse_net_view_shares_extracts_non_admin_shares(self):
        sample = """
Recursos compartidos en \\\\SERVER-FILES

Nombre del recurso compartido  Tipo   Usado como  Comentario
-------------------------------------------------------------------------------
PROYECTOS                      Disco
PLANOS                         Disco
ADMIN$                         Disco
IPC$                           IPC    Remoto
El comando se ha completado correctamente.
"""

        self.assertEqual(parse_net_view_shares(sample), ["PLANOS", "PROYECTOS"])


class LanComputerAgentMergeTests(unittest.TestCase):
    def test_merge_lan_computers_with_agents_adds_active_user(self):
        computers = [
            {
                "ip": "192.168.1.20",
                "equipo": "PC-ARQ-01",
                "mac": "AA-BB-CC",
                "estado_red": "Reachable",
                "interfaz": "Ethernet",
                "origen": "tabla_arp_windows",
            }
        ]
        agents = [
            {
                "equipo": "PC-ARQ-01",
                "usuario_pc": "ana",
                "last_seen_at": "2026-04-10 10:00:00",
            }
        ]

        result = merge_lan_computers_with_agents(computers, agents)

        self.assertEqual(result[0]["usuario_activo"], "ana")
        self.assertEqual(result[0]["agente"], "activo")
        self.assertEqual(result[0]["usuarios_activos"], 1)
        self.assertEqual(result[0]["usuarios_inactivos"], 0)

    def test_merge_lan_computers_with_agents_matches_by_reported_ip_and_counts_sessions(self):
        computers = [
            {
                "ip": "172.16.10.20",
                "equipo": "",
                "mac": "AA-BB-CC",
                "estado_red": "arp_activo",
                "interfaz": "bridge",
                "origen": "mikrotik_arp",
            }
        ]
        agents = [
            {
                "equipo": "PC-ARQ-01",
                "usuario_pc": "ana",
                "last_seen_at": "2026-04-10 10:00:00",
                "metadata": {
                    "ip_addresses": ["172.16.10.20"],
                    "usuarios_activos": 2,
                    "usuarios_inactivos": 1,
                    "usuarios_total": 3,
                    "usuarios_activos_lista": ["ana", "carlos"],
                    "usuarios_inactivos_lista": ["invitado"],
                    "cuentas_locales_activas": 4,
                    "cuentas_locales_inactivas": 2,
                    "cuentas_locales_total": 6,
                    "cuentas_locales_activas_lista": ["Administrador", "ana", "carlos", "soporte"],
                    "cuentas_locales_inactivas_lista": ["Invitado", "temporal"],
                    "ultimo_inicio_sesion_local": "2026-04-10T08:00:00",
                    "cuentas_locales_source": "Get-LocalUser",
                },
            }
        ]

        result = merge_lan_computers_with_agents(computers, agents)

        self.assertEqual(result[0]["agente"], "activo")
        self.assertEqual(result[0]["usuarios_activos"], 2)
        self.assertEqual(result[0]["usuarios_inactivos"], 1)
        self.assertEqual(result[0]["usuarios_total"], 3)
        self.assertEqual(result[0]["usuarios_activos_lista"], "ana, carlos")
        self.assertEqual(result[0]["cuentas_locales_activas"], 4)
        self.assertEqual(result[0]["cuentas_locales_inactivas"], 2)
        self.assertEqual(result[0]["cuentas_locales_total"], 6)
        self.assertIn("4 habilitadas", result[0]["actividad_cuenta_local"])


class GatewayNetworkTests(unittest.TestCase):
    def test_describe_gateway_network_derives_mikrotik_lan(self):
        result = describe_gateway_network("172.16.10.1", 24)

        self.assertEqual(result["red"], "172.16.10.0/24")
        self.assertEqual(result["gateway"], "172.16.10.1")
        self.assertEqual(result["hosts_estimados"], 254)
        self.assertEqual(result["origen"], "gateway_mikrotik")


class MikroTikInventoryTests(unittest.TestCase):
    def test_merge_mikrotik_api_networks_combines_router_addresses_and_dhcp(self):
        networks = merge_mikrotik_api_networks(
            "172.16.10.1",
            24,
            ip_addresses=[
                {
                    "address": "172.16.10.1/24",
                    "interface": "bridge-lan",
                    "disabled": "false",
                    "comment": "LAN principal",
                },
                {
                    "address": "10.10.20.1/24",
                    "interface": "vlan-ingenieria",
                    "disabled": "false",
                },
                {
                    "address": "192.168.99.1/24",
                    "interface": "apagada",
                    "disabled": "true",
                },
            ],
            dhcp_networks=[
                {
                    "address": "172.16.10.0/24",
                    "gateway": "172.16.10.1",
                    "dns-server": "172.16.10.1",
                }
            ],
        )

        by_network = {item["red"]: item for item in networks}

        self.assertIn("172.16.10.0/24", by_network)
        self.assertIn("10.10.20.0/24", by_network)
        self.assertNotIn("192.168.99.0/24", by_network)
        self.assertEqual(by_network["172.16.10.0/24"]["gateway"], "172.16.10.1")
        self.assertIn("mikrotik_ip_address", by_network["172.16.10.0/24"]["origen"])
        self.assertIn("mikrotik_dhcp_network", by_network["172.16.10.0/24"]["origen"])

    def test_merge_mikrotik_api_inventory_combines_dhcp_arp_and_neighbors(self):
        computers = merge_mikrotik_api_inventory(
            "172.16.10.1",
            24,
            dhcp_leases=[
                {
                    "address": "172.16.10.20",
                    "mac-address": "AA:BB:CC:DD:EE:01",
                    "host-name": "PC-ARQ-01",
                    "status": "bound",
                    "server": "dhcp1",
                },
                {
                    "address": "172.16.11.20",
                    "mac-address": "AA:BB:CC:DD:EE:02",
                    "host-name": "FUERA",
                    "status": "bound",
                },
            ],
            arp_entries=[
                {
                    "address": "172.16.10.20",
                    "mac-address": "AA:BB:CC:DD:EE:01",
                    "interface": "bridge-lan",
                    "complete": "true",
                }
            ],
            neighbors=[
                {
                    "address": "172.16.10.30",
                    "mac-address": "AA:BB:CC:DD:EE:03",
                    "identity": "PC-ING-02",
                    "interface": "bridge-lan",
                }
            ],
        )

        by_ip = {item["ip"]: item for item in computers}

        self.assertIn("172.16.10.1", by_ip)
        self.assertEqual(by_ip["172.16.10.20"]["equipo"], "PC-ARQ-01")
        self.assertIn("mikrotik_dhcp", by_ip["172.16.10.20"]["origen"])
        self.assertIn("mikrotik_arp", by_ip["172.16.10.20"]["origen"])
        self.assertEqual(by_ip["172.16.10.30"]["equipo"], "PC-ING-02")
        self.assertNotIn("172.16.11.20", by_ip)


class ManagedComputerTests(unittest.TestCase):
    def test_build_managed_computer_key_prefers_mac_then_name_then_ip(self):
        self.assertEqual(
            build_managed_computer_key({"mac": "AA:BB:CC:DD:EE:01", "equipo": "PC-ARQ-01", "ip": "172.16.10.20"}),
            "mac:aa-bb-cc-dd-ee-01",
        )
        self.assertEqual(
            build_managed_computer_key({"mac": "00-00-00-00-00-00", "equipo": "PC-ARQ-01", "ip": "172.16.10.20"}),
            "equipo:pc-arq-01",
        )
        self.assertEqual(
            build_managed_computer_key({"ip": "172.16.10.20"}),
            "ip:172.16.10.20",
        )


if __name__ == "__main__":
    unittest.main()
