#!/usr/bin/env python3
"""netops.py — типовые операции с узлами SR Linux через gNMI."""
import argparse
import json
import logging
import os
import sys
from datetime import datetime

import yaml
from pygnmi.client import gNMIclient

logging.disable(logging.WARNING)

INVENTORY = "inventory.yaml"
BGP_PATH = "/network-instance[name=default]/protocols/bgp/neighbor"


def load_inventory(path=INVENTORY):
    with open(path) as f:
        return yaml.safe_load(f)["nodes"]


def get_password():
    pw = os.environ.get("SRL_PASSWORD")
    if not pw:
        sys.exit("Ошибка: переменная окружения SRL_PASSWORD не задана")
    return pw


def connect(node, pw):
    return gNMIclient(
        target=(node["host"], node["port"]),
        username="admin",
        password=pw,
        skip_verify=True,
    )


def unwrap(resp, key):
    """Достаёт список по ключу, игнорируя префикс YANG-модуля."""
    for notif in resp.get("notification", []):
        for upd in notif.get("update", []):
            val = upd.get("val") or {}
            if not isinstance(val, dict):
                continue
            for k, v in val.items():
                if k.split(":")[-1] == key:
                    return v if isinstance(v, list) else [v]
    return []


def node_state(gc):
    ifaces = unwrap(gc.get(path=["/interface"], datatype="state"), "interface")
    neighbors = unwrap(gc.get(path=[BGP_PATH], datatype="state"), "neighbor")
    return ifaces, neighbors


def cmd_check(args):
    pw = get_password()
    failed = False

    print(f"{'Узел':<8} {'Интерфейсы up/enable':<22} {'BGP-соседи':<30} Итог")
    print("-" * 74)

    for node in load_inventory():
        name = node["name"]
        try:
            with connect(node, pw) as gc:
                ifaces, neighbors = node_state(gc)
        except Exception as e:
            print(f"{name:<8} {'НЕДОСТУПЕН':<22} {str(e)[:28]:<30} FAIL")
            failed = True
            continue

        enabled = [i for i in ifaces if i.get("admin-state") == "enable"]
        up = [i for i in enabled if i.get("oper-state") == "up"]
        broken = [i.get("name", "?") for i in enabled if i.get("oper-state") != "up"]

        bgp_bad = [
            f"{n.get('peer-address')}={n.get('session-state')}"
            for n in neighbors
            if n.get("session-state") != "established"
        ]

        node_fail = bool(broken or bgp_bad)
        failed = failed or node_fail

        bgp_text = "все established" if not bgp_bad else ", ".join(bgp_bad)
        print(f"{name:<8} {f'{len(up)}/{len(enabled)}':<22} {bgp_text:<30} "
              f"{'FAIL' if node_fail else 'OK'}")

        if broken:
            print(f"         не поднялись: {', '.join(broken)}")

    print("-" * 74)
    if failed:
        print("Итог: FAIL")
        sys.exit(1)
    print("Итог: OK")

def cmd_backup(args):
    pw = get_password()
    os.makedirs("backups", exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    failed = False

    for node in load_inventory():
        name = node["name"]
        try:
            with connect(node, pw) as gc:
                resp = gc.get(path=["/"], datatype="config")
        except Exception as e:
            print(f"{name}: недоступен ({e})")
            failed = True
            continue

        path = os.path.join("backups", f"{name}_{stamp}.json")
        with open(path, "w") as f:
            json.dump(resp, f, indent=2)
        print(f"{name}: сохранено в {path} ({os.path.getsize(path)} байт)")

    if failed:
        sys.exit(1)

def single_val(resp):
    """Для запроса одного объекта возвращает его словарь."""
    for notif in resp.get("notification", []):
        for upd in notif.get("update", []):
            v = upd.get("val")
            if isinstance(v, dict):
                return v
    return {}


def cmd_apply(args):
    pw = get_password()
    with open(args.file) as f:
        desired = yaml.safe_load(f)["nodes"]

    inventory = {n["name"]: n for n in load_inventory()}
    failed = False
    changes = 0

    for name, spec in desired.items():
        node = inventory.get(name)
        if node is None:
            print(f"{name}: нет в inventory.yaml, пропускаю")
            failed = True
            continue

        try:
            with connect(node, pw) as gc:
                for iface, descr in (spec.get("interfaces") or {}).items():
                    path = f"/interface[name={iface}]"
                    cur = single_val(gc.get(path=[path], datatype="config"))
                    old = cur.get("description", "")

                    if old == descr:
                        print(f"{name:<6} {iface:<14} без изменений")
                        continue

                    changes += 1
                    print(f"{name:<6} {iface:<14} '{old}' -> '{descr}'")

                    if args.commit:
                        gc.set(update=[(path, {"description": descr})])
                        print(f"{name:<6} {iface:<14} применено")
        except Exception as e:
            print(f"{name}: недоступен ({e})")
            failed = True

    print("-" * 60)
    if args.commit:
        print(f"Применено изменений: {changes}")
    elif changes:
        print(f"Найдено изменений: {changes}. Это dry-run, на узлах ничего не менялось.")
        print("Чтобы применить, запустите с флагом --commit")
    else:
        print("Изменений нет")

    if failed:
        sys.exit(1)

def main():
    parser = argparse.ArgumentParser(description="Операции с узлами SR Linux")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check", help="проверить состояние узлов")
    sub.add_parser("backup", help="сохранить конфигурации узлов")
    p_apply = sub.add_parser("apply", help="применить изменения из YAML")
    p_apply.add_argument("--file", default="changes.yaml", help="файл с изменениями")
    p_apply.add_argument("--commit", action="store_true", help="применить на узлах")
    
    args = parser.parse_args()
    if args.command == "check":
        cmd_check(args)
    elif args.command == "backup":
        cmd_backup(args)
    elif args.command == "apply":
        cmd_apply(args)
if __name__ == "__main__":
    main()
