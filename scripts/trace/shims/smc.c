/* Minimal AppleSMC power key reader (non-root), compiled on demand. */
#include <IOKit/IOKitLib.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

typedef struct { char major, minor, build, reserved[1]; uint16_t release; } SMCVers;
typedef struct { uint16_t version, length; uint32_t cpuPLimit, gpuPLimit, memPLimit; } SMCPLimit;
typedef struct { uint32_t dataSize; uint32_t dataType; char dataAttributes; } SMCKeyInfo;
typedef struct {
    uint32_t key;
    SMCVers vers;
    SMCPLimit pLimitData;
    SMCKeyInfo keyInfo;
    char result, status, data8;
    uint32_t data32;
    unsigned char bytes[32];
} SMCKeyData;

static io_connect_t g_conn;

static uint32_t k2u(const char *s) {
    return ((uint32_t)(unsigned char)s[0] << 24)
         | ((uint32_t)(unsigned char)s[1] << 16)
         | ((uint32_t)(unsigned char)s[2] << 8)
         | (uint32_t)(unsigned char)s[3];
}

static void u2k(uint32_t v, char *s) {
    s[0] = (char)(v >> 24);
    s[1] = (char)(v >> 16);
    s[2] = (char)(v >> 8);
    s[3] = (char)v;
    s[4] = 0;
}

static int smc_call(SMCKeyData *in, SMCKeyData *out) {
    size_t sz = sizeof(SMCKeyData);
    return IOConnectCallStructMethod(g_conn, 2, in, sizeof(SMCKeyData), out, &sz);
}

static int readkey(uint32_t key, SMCKeyData *out) {
    SMCKeyData in = {0};
    in.key = key;
    in.data8 = 9;
    if (smc_call(&in, out)) return -1;
    SMCKeyInfo info = out->keyInfo;
    memset(&in, 0, sizeof in);
    in.key = key;
    in.keyInfo.dataSize = info.dataSize;
    in.data8 = 5;
    if (smc_call(&in, out)) return -1;
    out->keyInfo = info;
    return out->result;
}

static int read_flt(uint32_t key, float *v) {
    SMCKeyData o = {0};
    if (readkey(key, &o)) return -1;
    char t[5];
    u2k(o.keyInfo.dataType, t);
    if (strcmp(t, "flt ") != 0 || o.keyInfo.dataSize != 4) return -2;
    memcpy(v, o.bytes, 4);
    return 0;
}

int main(int argc, char **argv) {
    io_service_t svc = IOServiceGetMatchingService(kIOMainPortDefault, IOServiceMatching("AppleSMC"));
    if (!svc || IOServiceOpen(svc, mach_task_self(), 0, &g_conn)) {
        fprintf(stderr, "cannot open AppleSMC\n");
        return 1;
    }
    if (argc > 1 && strcmp(argv[1], "list") == 0) {
        SMCKeyData o2 = {0};
        if (readkey(k2u("#KEY"), &o2) == 0) {
            uint32_t n = ((uint32_t)o2.bytes[0] << 24) | ((uint32_t)o2.bytes[1] << 16)
                       | ((uint32_t)o2.bytes[2] << 8) | (uint32_t)o2.bytes[3];
            for (uint32_t i = 0; i < n; i++) {
                SMCKeyData a = {0}, b = {0};
                a.data8 = 8;
                a.data32 = i;
                if (smc_call(&a, &b)) continue;
                char name[5];
                u2k(b.key, name);
                if (name[0] != 'P') continue;
                float v = 0.0f;
                if (read_flt(b.key, &v) == 0) {
                    printf("%s\t%.3f\n", name, v);
                }
            }
        }
        return 0;
    }
    if (argc > 3 && strcmp(argv[1], "watch") == 0) {
        int ms = atoi(argv[2]);
        struct timespec ts;
        for (;;) {
            clock_gettime(CLOCK_REALTIME, &ts);
            printf("%.3f", ts.tv_sec + ts.tv_nsec / 1e9);
            for (int i = 3; i < argc; i++) {
                float v = -1.0f;
                read_flt(k2u(argv[i]), &v);
                printf(",%.4f", v);
            }
            printf("\n");
            fflush(stdout);
            usleep((useconds_t)(ms * 1000));
        }
    }
    return 0;
}
