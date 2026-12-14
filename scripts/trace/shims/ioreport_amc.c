/* Delta of IOReport channels (AMC Stats / Energy Model) over N ms, compiled on demand. */
#include <CoreFoundation/CoreFoundation.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

typedef struct __IOReportSubscriptionCF *IOReportSubscriptionRef;
extern CFDictionaryRef IOReportCopyAllChannels(uint64_t, uint64_t);
extern CFDictionaryRef IOReportCopyChannelsInGroup(CFStringRef, CFStringRef, uint64_t, uint64_t, uint64_t);
extern IOReportSubscriptionRef IOReportCreateSubscription(
    void *, CFMutableDictionaryRef, CFMutableDictionaryRef *, uint64_t, CFTypeRef);
extern CFDictionaryRef IOReportCreateSamples(IOReportSubscriptionRef, CFMutableDictionaryRef, CFTypeRef);
extern CFDictionaryRef IOReportCreateSamplesDelta(CFDictionaryRef, CFDictionaryRef, CFTypeRef);
extern CFStringRef IOReportChannelGetChannelName(CFDictionaryRef);
extern CFStringRef IOReportChannelGetGroup(CFDictionaryRef);
extern CFStringRef IOReportChannelGetSubGroup(CFDictionaryRef);
extern CFStringRef IOReportChannelGetUnitLabel(CFDictionaryRef);
extern int IOReportChannelGetFormat(CFDictionaryRef);
extern int64_t IOReportSimpleGetIntegerValue(CFDictionaryRef, int32_t);

static void cstr(CFStringRef s, char *buf, size_t n) {
    buf[0] = 0;
    if (s) CFStringGetCString(s, buf, (CFIndex)n, kCFStringEncodingUTF8);
}

int main(int argc, char **argv) {
    int ms = argc > 1 ? atoi(argv[1]) : 1000;
    const char *group = argc > 2 ? argv[2] : NULL;
    CFDictionaryRef chans;
    if (group) {
        CFStringRef g = CFStringCreateWithCString(NULL, group, kCFStringEncodingUTF8);
        chans = IOReportCopyChannelsInGroup(g, NULL, 0, 0, 0);
        if (g) CFRelease(g);
    } else {
        chans = IOReportCopyAllChannels(0, 0);
    }
    if (!chans) return 1;
    CFMutableDictionaryRef desired = CFDictionaryCreateMutableCopy(kCFAllocatorDefault, 0, chans);
    CFMutableDictionaryRef subbed = NULL;
    IOReportSubscriptionRef sub = IOReportCreateSubscription(NULL, desired, &subbed, 0, NULL);
    if (!sub || !subbed) return 1;
    CFDictionaryRef a = IOReportCreateSamples(sub, subbed, NULL);
    usleep((useconds_t)(ms * 1000));
    CFDictionaryRef b = IOReportCreateSamples(sub, subbed, NULL);
    CFDictionaryRef d = IOReportCreateSamplesDelta(a, b, NULL);
    CFArrayRef arr = d ? CFDictionaryGetValue(d, CFSTR("IOReportChannels")) : NULL;
    for (CFIndex i = 0; arr && i < CFArrayGetCount(arr); i++) {
        CFDictionaryRef ch = CFArrayGetValueAtIndex(arr, i);
        char name[256], unit[64], grp[128], sg[128];
        cstr(IOReportChannelGetChannelName(ch), name, sizeof name);
        cstr(IOReportChannelGetUnitLabel(ch), unit, sizeof unit);
        cstr(IOReportChannelGetGroup(ch), grp, sizeof grp);
        cstr(IOReportChannelGetSubGroup(ch), sg, sizeof sg);
        int fmt = IOReportChannelGetFormat(ch);
        if (fmt != 1) continue;
        int64_t v = IOReportSimpleGetIntegerValue(ch, 0);
        if (group || ((strstr(unit, "J") || strstr(unit, "W")) && v != 0)) {
            printf("%s\t%s\t%s\t%s\t%lld\n", grp, sg, name, unit, (long long)v);
        }
    }
    return 0;
}
