/* Minimal macOS os_signpost shim compiled on demand into the trace cache dir.
 * Uses compile-time literal names so strings stay in __TEXT,__oslogstring.
 */
#include <os/log.h>
#include <os/signpost.h>
#include <stdint.h>
#include <string.h>

static os_log_t g_poi_log = NULL;

void lsr_signpost_init(void) {
    if (!g_poi_log) {
        g_poi_log = os_log_create("com.localsr.trace", "PointsOfInterest");
    }
}

uint64_t lsr_signpost_begin(const char *phase, const char *detail) {
    lsr_signpost_init();
    if (!os_signpost_enabled(g_poi_log)) {
        return 0;
    }
    os_signpost_id_t spid = os_signpost_id_generate(g_poi_log);
    const char *msg = detail ? detail : "";
    if (!phase) {
        os_signpost_interval_begin(g_poi_log, spid, "phase", "%{public}s", msg);
    } else if (strcmp(phase, "job") == 0) {
        os_signpost_interval_begin(g_poi_log, spid, "job", "%{public}s", msg);
    } else if (strcmp(phase, "tile") == 0) {
        os_signpost_interval_begin(g_poi_log, spid, "tile", "%{public}s", msg);
    } else if (strcmp(phase, "prep") == 0) {
        os_signpost_interval_begin(g_poi_log, spid, "prep", "%{public}s", msg);
    } else if (strcmp(phase, "forward") == 0) {
        os_signpost_interval_begin(g_poi_log, spid, "forward", "%{public}s", msg);
    } else if (strcmp(phase, "post") == 0) {
        os_signpost_interval_begin(g_poi_log, spid, "post", "%{public}s", msg);
    } else if (strcmp(phase, "write") == 0) {
        os_signpost_interval_begin(g_poi_log, spid, "write", "%{public}s", msg);
    } else if (strcmp(phase, "compile") == 0) {
        os_signpost_interval_begin(g_poi_log, spid, "compile", "%{public}s", msg);
    } else if (strcmp(phase, "gate") == 0) {
        os_signpost_interval_begin(g_poi_log, spid, "gate", "%{public}s", msg);
    } else {
        os_signpost_interval_begin(g_poi_log, spid, "phase", "%{public}s", msg);
    }
    return (uint64_t)spid;
}

void lsr_signpost_end(const char *phase, uint64_t raw_spid, const char *detail) {
    if (!raw_spid || !g_poi_log || !os_signpost_enabled(g_poi_log)) {
        return;
    }
    os_signpost_id_t spid = (os_signpost_id_t)raw_spid;
    const char *msg = detail ? detail : "";
    if (!phase) {
        os_signpost_interval_end(g_poi_log, spid, "phase", "%{public}s", msg);
    } else if (strcmp(phase, "job") == 0) {
        os_signpost_interval_end(g_poi_log, spid, "job", "%{public}s", msg);
    } else if (strcmp(phase, "tile") == 0) {
        os_signpost_interval_end(g_poi_log, spid, "tile", "%{public}s", msg);
    } else if (strcmp(phase, "prep") == 0) {
        os_signpost_interval_end(g_poi_log, spid, "prep", "%{public}s", msg);
    } else if (strcmp(phase, "forward") == 0) {
        os_signpost_interval_end(g_poi_log, spid, "forward", "%{public}s", msg);
    } else if (strcmp(phase, "post") == 0) {
        os_signpost_interval_end(g_poi_log, spid, "post", "%{public}s", msg);
    } else if (strcmp(phase, "write") == 0) {
        os_signpost_interval_end(g_poi_log, spid, "write", "%{public}s", msg);
    } else if (strcmp(phase, "compile") == 0) {
        os_signpost_interval_end(g_poi_log, spid, "compile", "%{public}s", msg);
    } else if (strcmp(phase, "gate") == 0) {
        os_signpost_interval_end(g_poi_log, spid, "gate", "%{public}s", msg);
    } else {
        os_signpost_interval_end(g_poi_log, spid, "phase", "%{public}s", msg);
    }
}
