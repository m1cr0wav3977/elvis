import configparser


OPERATOR_HEADERS = {"Authorization": "Bearer test-secret"}
MANAGER_HEADERS = {"Authorization": "Bearer manager-secret"}
WORKER_HEADERS = {"Authorization": "Bearer worker-secret"}


def configure_auth(config: configparser.ConfigParser) -> None:
    node_type = config["node"]["type"]
    node_id = config["node"].get("id") or f"{node_type}-1"
    config["node"]["id"] = node_id
    outgoing = {
        "manager-1": "manager-secret",
        "manager-2": "manager-2-secret",
        "worker-1": "worker-secret",
        "worker-2": "worker-2-secret",
    }.get(node_id, f"{node_id}-secret")
    config["auth"] = {"node_token": outgoing}
    config["trusted:operator"] = {"role": "operator", "token": "test-secret"}
    if node_type == "worker":
        config["auth"]["approved_manager"] = "manager-1"
        config["trusted:manager-1"] = {"role": "manager", "token": "manager-secret"}
        config["trusted:manager-2"] = {"role": "manager", "token": "manager-2-secret"}
    else:
        config["trusted:worker-1"] = {"role": "worker", "token": "worker-secret"}
        config["trusted:worker-2"] = {"role": "worker", "token": "worker-2-secret"}
