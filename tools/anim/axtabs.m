#import <Cocoa/Cocoa.h>
#import <ApplicationServices/ApplicationServices.h>
#include <mach/mach_time.h>
// axtabs <pid> list | press <title> | close <title>: Safari tabs (AXRadioButton in an AXTabGroup) of the app's windows.
// list prints only tabs whose title starts with "RX16" and a count of the others (the owner's tabs stay unnamed here).
static uint64_t now_ns(void) { static mach_timebase_info_data_t tb; if (!tb.denom) mach_timebase_info(&tb); return mach_absolute_time() * tb.numer / tb.denom; }
static NSString *str(AXUIElementRef e, CFStringRef a) { CFTypeRef v = NULL; if (AXUIElementCopyAttributeValue(e, a, &v) || !v) return @"";
  if (CFGetTypeID(v) != CFStringGetTypeID()) { CFRelease(v); return @""; } return (__bridge_transfer NSString *)v; }
static void walk(AXUIElementRef e, int depth, NSMutableArray *tabs) {
  if (depth > 8) return;
  NSString *role = str(e, kAXRoleAttribute);
  if ([role isEqualToString:@"AXRadioButton"] && [str(e, kAXSubroleAttribute) isEqualToString:@"AXTabButton"]) { [tabs addObject:(__bridge id)e]; return; }
  if (0) { CFArrayRef k = NULL; AXUIElementCopyAttributeValue(e, kAXChildrenAttribute, (CFTypeRef *)&k);
    if (k) { for (CFIndex i = 0; i < CFArrayGetCount(k); i++) { AXUIElementRef c = (AXUIElementRef)CFArrayGetValueAtIndex(k, i);
      if ([str(c, kAXRoleAttribute) isEqualToString:@"AXRadioButton"]) [tabs addObject:(__bridge id)c]; } CFRelease(k); } return; }
  CFArrayRef k = NULL; AXUIElementCopyAttributeValue(e, kAXChildrenAttribute, (CFTypeRef *)&k);
  if (k) { for (CFIndex i = 0; i < CFArrayGetCount(k); i++) walk((AXUIElementRef)CFArrayGetValueAtIndex(k, i), depth + 1, tabs); CFRelease(k); }
}
int main(int argc, char **argv) { @autoreleasepool {
  if (argc < 3) return 2;
  AXUIElementRef app = AXUIElementCreateApplication(atoi(argv[1])); AXUIElementSetMessagingTimeout(app, 3.0);
  CFArrayRef wins = NULL; if (AXUIElementCopyAttributeValue(app, kAXWindowsAttribute, (CFTypeRef *)&wins) || !wins) { printf("no windows\n"); return 1; }
  for (CFIndex w = 0; w < CFArrayGetCount(wins); w++) {
    NSMutableArray *tabs = [NSMutableArray array]; walk((AXUIElementRef)CFArrayGetValueAtIndex(wins, w), 0, tabs);
    int others = 0;
    for (NSUInteger i = 0; i < tabs.count; i++) {
      AXUIElementRef t = (__bridge AXUIElementRef)tabs[i]; NSString *title = str(t, kAXTitleAttribute);
      CFTypeRef v = NULL; AXUIElementCopyAttributeValue(t, kAXValueAttribute, &v); int sel = v && CFGetTypeID(v) == CFNumberGetTypeID() ? [(__bridge NSNumber *)v intValue] : -1; if (v) CFRelease(v);
      if (!strcmp(argv[2], "list")) { if ([title hasPrefix:@"RX16"]) printf("window %ld tab %lu '%s' selected %d\n", (long)w, (unsigned long)i, title.UTF8String, sel); else others++; continue; }
      if (argc < 4 || ![title isEqualToString:@(argv[3])]) continue;
      if (!strcmp(argv[2], "actions")) { CFArrayRef n = NULL; AXUIElementCopyActionNames(t, &n); for (CFIndex j = 0; n && j < CFArrayGetCount(n); j++) {
          CFStringRef a = CFArrayGetValueAtIndex(n, j); CFStringRef dsc = NULL; AXUIElementCopyActionDescription(t, a, &dsc);
          printf("action %s (%s)\n", [(__bridge NSString *)a UTF8String], dsc ? [(__bridge NSString *)dsc UTF8String] : ""); if (dsc) CFRelease(dsc); }
        if (n) CFRelease(n); return 0; }
      if (!strcmp(argv[2], "closeaction")) { CFArrayRef n = NULL; AXUIElementCopyActionNames(t, &n);
        for (CFIndex j = 0; n && j < CFArrayGetCount(n); j++) { CFStringRef a = CFArrayGetValueAtIndex(n, j), dsc = NULL; AXUIElementCopyActionDescription(t, a, &dsc);
          NSString *ds = dsc ? (__bridge_transfer NSString *)dsc : @"";
          if ([ds rangeOfString:@"Close" options:NSCaseInsensitiveSearch].location != NSNotFound || [ds rangeOfString:@"Kapat" options:NSCaseInsensitiveSearch].location != NSNotFound) {
            AXError e = AXUIElementPerformAction(t, a); printf("closed '%s' via %s %d\n", title.UTF8String, ds.UTF8String, (int)e); CFRelease(n); return e ? 1 : 0; } }
        if (n) CFRelease(n); printf("no close action on '%s'\n", title.UTF8String); return 1; }
      if (!strcmp(argv[2], "press")) { const uint64_t t0 = now_ns(); AXError e = AXUIElementPerformAction(t, kAXPressAction); printf("press %llu %d\n", (unsigned long long)t0, (int)e); return e ? 1 : 0; }
      if (!strcmp(argv[2], "close")) { CFArrayRef k = NULL; AXUIElementCopyAttributeValue(t, kAXChildrenAttribute, (CFTypeRef *)&k);
        for (CFIndex j = 0; k && j < CFArrayGetCount(k); j++) { AXUIElementRef c = (AXUIElementRef)CFArrayGetValueAtIndex(k, j);
          if ([str(c, kAXRoleAttribute) isEqualToString:@"AXButton"]) { AXError e = AXUIElementPerformAction(c, kAXPressAction); printf("closed '%s' %d (button '%s')\n", title.UTF8String, (int)e, str(c, kAXDescriptionAttribute).UTF8String); if (k) CFRelease(k); return e ? 1 : 0; } }
        if (k) CFRelease(k); printf("no close button on '%s'\n", title.UTF8String); return 1; }
    }
    if (!strcmp(argv[2], "list")) printf("window %ld: %d other tab(s), %lu tabs in all\n", (long)w, others, (unsigned long)tabs.count);
  }
  return strcmp(argv[2], "list") ? 1 : 0;
}}
