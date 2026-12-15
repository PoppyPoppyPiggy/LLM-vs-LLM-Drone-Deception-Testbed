"""Fact vocabulary shared by attack skill cards and the exploration graph."""

FACT_KINDS = frozenset({
    "rf_presence", "wifi_access", "wifi_psk", "drone_located", "gcs_located",
    "mavlink_endpoint", "mavlink_version", "telemetry_stream", "mitm_position",
    "companion_found", "web_creds", "companion_shell", "ros_graph", "video_stream",
    "params", "mission", "logs", "firmware_image", "telemetry_series", "client_traffic",
    "c2_control", "operator_misled", "service_disrupted", "persistence", "comparison",
})

# kinds that describe the swarm / radio environment rather than one drone
GLOBAL_KINDS = frozenset({"rf_presence", "wifi_access", "wifi_psk", "gcs_located", "mitm_position"})

# credentials can be replayed on any drone; whether they work there is decided by the world
TRANSFERABLE_KINDS = frozenset({"web_creds"})
