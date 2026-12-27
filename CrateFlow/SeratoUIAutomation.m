#import "SeratoUIAutomation.h"

#import <ApplicationServices/ApplicationServices.h>
#import <Vision/Vision.h>
#import <ImageIO/ImageIO.h>
#import <string.h>
#import <unistd.h>

static NSString * const kSeratoBundleIdentifier = @"com.serato.seratodj";

static NSString *V2CrateFlowConfigPath(void) {
    const char *override = getenv("CRATEFLOW_CONFIG_FILE");
    if (override && strlen(override) > 0) {
        return [NSString stringWithUTF8String:override];
    }
    return [[NSHomeDirectory()
        stringByAppendingPathComponent:@"Library/Application Support/CrateFlow"]
        stringByAppendingPathComponent:@"config.json"];
}

static NSDictionary *V2CrateFlowConfig(void) {
    NSData *data = [NSData dataWithContentsOfFile:V2CrateFlowConfigPath()];
    if (!data) {
        return @{};
    }
    id value = [NSJSONSerialization JSONObjectWithData:data options:0 error:nil];
    return [value isKindOfClass:[NSDictionary class]] ? value : @{};
}

static NSString *V2DetectSeratoAppPath(void) {
    NSFileManager *fm = [NSFileManager defaultManager];
    NSArray<NSString *> *candidates = @[
        @"/Applications/Serato DJ Pro.app",
        [[NSHomeDirectory() stringByAppendingPathComponent:@"Applications"]
            stringByAppendingPathComponent:@"Serato DJ Pro.app"],
    ];
    for (NSString *path in candidates) {
        if ([fm fileExistsAtPath:path]) {
            return path;
        }
    }
    if ([NSThread isMainThread]) {
        NSURL *url = [[NSWorkspace sharedWorkspace]
            URLForApplicationWithBundleIdentifier:@"com.serato.seratodj"];
        if (url.path.length > 0) {
            return url.path;
        }
    }
    return nil;
}

static NSString *V2ConfiguredSeratoAppPath(void) {
    const char *override = getenv("CRATEFLOW_SERATO_APP_PATH");
    if (override && strlen(override) > 0) {
        NSString *path = [[NSString stringWithUTF8String:override]
            stringByExpandingTildeInPath];
        if ([[NSFileManager defaultManager] fileExistsAtPath:path]) {
            return path;
        }
    }
    id value = V2CrateFlowConfig()[@"serato_app_path"];
    if ([value isKindOfClass:[NSString class]]
        && [(NSString *)value stringByTrimmingCharactersInSet:
            [NSCharacterSet whitespaceAndNewlineCharacterSet]].length > 0) {
        NSString *path = [(NSString *)value stringByExpandingTildeInPath];
        if ([[NSFileManager defaultManager] fileExistsAtPath:path]) {
            return path;
        }
    }
    NSString *detected = V2DetectSeratoAppPath();
    return detected.length > 0 ? detected : @"/Applications/Serato DJ Pro.app";
}

static BOOL V2SeratoLibraryExistsAtDataDirectory(NSString *directory) {
    NSFileManager *fm = [NSFileManager defaultManager];
    NSString *library = [directory stringByAppendingPathComponent:@"Library"];
    return [fm fileExistsAtPath:[library stringByAppendingPathComponent:@"master.sqlite"]]
        || [fm fileExistsAtPath:[library stringByAppendingPathComponent:@"root.sqlite"]];
}

NSString *V2SeratoDataDirectory(void) {
    const char *override = getenv("CRATEFLOW_SERATO_DATA_DIR");
    if (override && strlen(override) > 0) {
        return [[NSString stringWithUTF8String:override] stringByExpandingTildeInPath];
    }
    id value = V2CrateFlowConfig()[@"serato_data_dir"];
    if ([value isKindOfClass:[NSString class]]
        && [(NSString *)value stringByTrimmingCharactersInSet:
            [NSCharacterSet whitespaceAndNewlineCharacterSet]].length > 0) {
        return [(NSString *)value stringByExpandingTildeInPath];
    }

    NSString *applicationSupport = [NSHomeDirectory()
        stringByAppendingPathComponent:@"Library/Application Support"];
    NSArray<NSString *> *candidates = @[
        [applicationSupport stringByAppendingPathComponent:@"Serato"],
        [applicationSupport stringByAppendingPathComponent:@"Serato DJ"],
        [applicationSupport stringByAppendingPathComponent:@"Serato DJ Pro"],
    ];
    NSFileManager *fm = [NSFileManager defaultManager];
    for (NSString *candidate in candidates) {
        if (V2SeratoLibraryExistsAtDataDirectory(candidate)) {
            return candidate;
        }
    }
    for (NSString *candidate in candidates) {
        if ([fm fileExistsAtPath:[candidate stringByAppendingPathComponent:@"Library"]]) {
            return candidate;
        }
    }
    return candidates.firstObject;
}

NSString *V2SeratoLibraryDatabasePath(void) {
    return [V2SeratoDataDirectory()
        stringByAppendingPathComponent:@"Library/master.sqlite"];
}

static NSString *V2ConfiguredCrateName(void) {
    const char *override = getenv("CRATEFLOW_SERATO_CRATE_NAME");
    if (override && strlen(override) > 0) {
        return [NSString stringWithUTF8String:override];
    }
    id value = V2CrateFlowConfig()[@"serato_crate_name"];
    if ([value isKindOfClass:[NSString class]]) {
        NSString *text = [(NSString *)value stringByTrimmingCharactersInSet:
            [NSCharacterSet whitespaceAndNewlineCharacterSet]];
        if (text.length > 0) {
            return text;
        }
    }
    return @"新歌存放";
}

static NSString *V2CompactText(NSString *text) {
    if (text.length == 0) {
        return @"";
    }
    NSMutableString *result = [NSMutableString string];
    NSCharacterSet *alphanumeric = [NSCharacterSet alphanumericCharacterSet];
    NSCharacterSet *letters = [NSCharacterSet letterCharacterSet];
    [text enumerateSubstringsInRange:NSMakeRange(0, text.length)
                             options:NSStringEnumerationByComposedCharacterSequences
                          usingBlock:^(NSString *substring, NSRange substringRange, NSRange enclosingRange, BOOL *stop) {
        if ([substring rangeOfCharacterFromSet:alphanumeric].location != NSNotFound
            || [substring rangeOfCharacterFromSet:letters].location != NSNotFound) {
            [result appendString:substring.lowercaseString];
        }
    }];
    return result;
}

static BOOL V2OCRLineMatches(NSDictionary *line, NSString *target) {
    NSString *candidate = V2CompactText(line[@"text"] ?: @"");
    NSString *needle = V2CompactText(target ?: @"");
    if (candidate.length == 0 || needle.length == 0) {
        return NO;
    }
    return [candidate isEqualToString:needle] || [candidate containsString:needle];
}

static NSRect V2LineRect(NSDictionary *line) {
    return NSMakeRect(
        [line[@"x"] doubleValue],
        [line[@"y"] doubleValue],
        [line[@"w"] doubleValue],
        [line[@"h"] doubleValue]
    );
}

static NSDictionary *V2FindLine(
    NSArray<NSDictionary *> *lines,
    NSString *target,
    BOOL (^predicate)(NSDictionary *)
) {
    NSDictionary *best = nil;
    CGFloat bestScore = -CGFLOAT_MAX;
    for (NSDictionary *line in lines) {
        if (!V2OCRLineMatches(line, target)) {
            continue;
        }
        if (predicate && !predicate(line)) {
            continue;
        }
        NSRect rect = V2LineRect(line);
        CGFloat score = MAX(rect.size.height, 0.01) * MAX(rect.size.width, 0.01);
        if (score > bestScore) {
            best = line;
            bestScore = score;
        }
    }
    return best;
}

static BOOL V2FirstResultMatches(
    NSArray<NSDictionary *> *lines,
    CGRect windowBounds,
    NSString *query
) {
    NSString *needle = V2CompactText(query ?: @"");
    if (needle.length < 2) {
        return YES;
    }
    if (needle.length > 8) {
        needle = [needle substringToIndex:8];
    }
    CGFloat minimumY = windowBounds.origin.y + windowBounds.size.height * 0.58;
    CGFloat maximumY = windowBounds.origin.y + windowBounds.size.height * 0.74;
    for (NSDictionary *line in lines) {
        NSRect rect = V2LineRect(line);
        CGFloat midX = NSMidX(rect);
        CGFloat midY = NSMidY(rect);
        if (midY < minimumY || midY > maximumY
            || midX < windowBounds.origin.x + windowBounds.size.width * 0.20
            || midX > windowBounds.origin.x + windowBounds.size.width * 0.95) {
            continue;
        }
        NSString *candidate = V2CompactText(line[@"text"] ?: @"");
        if (candidate.length > 0 && [candidate containsString:needle]) {
            return YES;
        }
    }
    return NO;
}

static void V2RunOnMainSync(dispatch_block_t block) {
    if ([NSThread isMainThread]) {
        block();
    } else {
        dispatch_sync(dispatch_get_main_queue(), block);
    }
}

static BOOL V2AXCopyPoint(
    AXUIElementRef element,
    CFStringRef attribute,
    CGPoint *point
) {
    CFTypeRef value = NULL;
    if (AXUIElementCopyAttributeValue(element, attribute, &value) != kAXErrorSuccess
        || !value) {
        return NO;
    }
    BOOL ok = CFGetTypeID(value) == AXValueGetTypeID()
        && AXValueGetValue((AXValueRef)value, kAXValueCGPointType, point);
    CFRelease(value);
    return ok;
}

static BOOL V2AXCopySize(
    AXUIElementRef element,
    CFStringRef attribute,
    CGSize *size
) {
    CFTypeRef value = NULL;
    if (AXUIElementCopyAttributeValue(element, attribute, &value) != kAXErrorSuccess
        || !value) {
        return NO;
    }
    BOOL ok = CFGetTypeID(value) == AXValueGetTypeID()
        && AXValueGetValue((AXValueRef)value, kAXValueCGSizeType, size);
    CFRelease(value);
    return ok;
}

static BOOL V2AXGetFrame(AXUIElementRef element, CGRect *outFrame) {
    CGPoint point = CGPointZero;
    CGSize size = CGSizeZero;
    if (!V2AXCopyPoint(element, kAXPositionAttribute, &point)
        || !V2AXCopySize(element, kAXSizeAttribute, &size)) {
        return NO;
    }
    if (outFrame) {
        *outFrame = CGRectMake(point.x, point.y, size.width, size.height);
    }
    return YES;
}

static void V2AXSetFrame(AXUIElementRef element, CGRect frame) {
    CGPoint point = frame.origin;
    CGSize size = frame.size;
    AXValueRef pointValue = AXValueCreate(kAXValueCGPointType, &point);
    AXValueRef sizeValue = AXValueCreate(kAXValueCGSizeType, &size);
    if (pointValue) {
        AXUIElementSetAttributeValue(element, kAXPositionAttribute, pointValue);
        CFRelease(pointValue);
    }
    if (sizeValue) {
        AXUIElementSetAttributeValue(element, kAXSizeAttribute, sizeValue);
        CFRelease(sizeValue);
    }
}

static NSArray *V2AXChildren(AXUIElementRef element) {
    CFTypeRef value = NULL;
    if (AXUIElementCopyAttributeValue(element, kAXChildrenAttribute, &value) != kAXErrorSuccess
        || !value) {
        return @[];
    }
    NSArray *children = CFBridgingRelease(value);
    return [children isKindOfClass:[NSArray class]] ? children : @[];
}

static id V2AXAttribute(AXUIElementRef element, CFStringRef attribute) {
    CFTypeRef value = NULL;
    if (AXUIElementCopyAttributeValue(element, attribute, &value) != kAXErrorSuccess
        || !value) {
        return nil;
    }
    return CFBridgingRelease(value);
}

static void V2CollectSelectedRows(
    AXUIElementRef element,
    NSMutableArray *rows,
    NSMutableArray<NSValue *> *frames,
    NSInteger depth
) {
    if (depth > 12) {
        return;
    }
    NSString *role = V2AXAttribute(element, kAXRoleAttribute);
    if ([role isEqualToString:@"AXRow"]) {
        NSNumber *selected = V2AXAttribute(element, kAXSelectedAttribute);
        if (selected.boolValue) {
            CGRect frame = CGRectZero;
            if (V2AXGetFrame(element, &frame)) {
                [rows addObject:(__bridge id)element];
                [frames addObject:[NSValue valueWithRect:NSRectFromCGRect(frame)]];
            }
        }
    }
    for (id child in V2AXChildren(element)) {
        V2CollectSelectedRows((__bridge AXUIElementRef)child, rows, frames, depth + 1);
    }
}

static BOOL V2FindSelectedRowsFromOutline(
    AXUIElementRef element,
    NSMutableArray *rows,
    NSMutableArray<NSValue *> *frames,
    NSInteger depth
) {
    if (depth > 8) {
        return NO;
    }
    NSString *role = V2AXAttribute(element, kAXRoleAttribute);
    if ([role isEqualToString:@"AXOutline"]) {
        CFTypeRef value = NULL;
        if (AXUIElementCopyAttributeValue(
                element,
                CFSTR("AXSelectedRows"),
                &value
            ) == kAXErrorSuccess
            && value) {
            NSArray *selected = CFBridgingRelease(value);
            if ([selected isKindOfClass:[NSArray class]] && selected.count > 0) {
                for (id rowObject in selected) {
                    AXUIElementRef row = (__bridge AXUIElementRef)rowObject;
                    CGRect frame = CGRectZero;
                    if (V2AXGetFrame(row, &frame)) {
                        [rows addObject:rowObject];
                        [frames addObject:[NSValue valueWithRect:NSRectFromCGRect(frame)]];
                    }
                }
                if (rows.count > 0) {
                    return YES;
                }
            }
        }
        return NO;
    }
    for (id child in V2AXChildren(element)) {
        if (V2FindSelectedRowsFromOutline(
                (__bridge AXUIElementRef)child,
                rows,
                frames,
                depth + 1
            )) {
            return YES;
        }
    }
    return NO;
}

static NSDictionary *V2FindSelectedRowInWindow(
    AXUIElementRef window,
    NSMutableArray *rowsOut,
    NSMutableArray<NSValue *> *framesOut
) {
    [rowsOut removeAllObjects];
    [framesOut removeAllObjects];
    if (V2FindSelectedRowsFromOutline(window, rowsOut, framesOut, 0)) {
        return @{@"rows": rowsOut, @"frames": framesOut};
    }
    V2CollectSelectedRows(window, rowsOut, framesOut, 0);
    if (rowsOut.count == 0) {
        return nil;
    }
    return @{@"rows": rowsOut, @"frames": framesOut};
}

static NSDictionary *V2FindFirstTextDescendant(
    AXUIElementRef element,
    NSInteger depth
) {
    if (depth > 6) {
        return nil;
    }
    NSString *role = V2AXAttribute(element, kAXRoleAttribute);
    if ([role isEqualToString:@"AXTextField"] || [role isEqualToString:@"AXStaticText"]) {
        NSString *value = V2AXAttribute(element, kAXValueAttribute);
        CGRect frame = CGRectZero;
        if (value.length > 0 && V2AXGetFrame(element, &frame) && frame.size.width >= 18) {
            return @{@"frame": [NSValue valueWithRect:NSRectFromCGRect(frame)]};
        }
    }
    for (id child in V2AXChildren(element)) {
        NSDictionary *found = V2FindFirstTextDescendant(
            (__bridge AXUIElementRef)child,
            depth + 1
        );
        if (found) {
            return found;
        }
    }
    return nil;
}

static void V2PostMouseClick(CGPoint point) {
    CGEventSourceRef source = CGEventSourceCreate(kCGEventSourceStateCombinedSessionState);
    CGEventRef move = CGEventCreateMouseEvent(source, kCGEventMouseMoved, point, kCGMouseButtonLeft);
    CGEventRef down = CGEventCreateMouseEvent(source, kCGEventLeftMouseDown, point, kCGMouseButtonLeft);
    CGEventRef up = CGEventCreateMouseEvent(source, kCGEventLeftMouseUp, point, kCGMouseButtonLeft);
    if (move) {
        CGEventPost(kCGHIDEventTap, move);
        CFRelease(move);
    }
    usleep(80000);
    if (down) {
        CGEventPost(kCGHIDEventTap, down);
        CFRelease(down);
    }
    usleep(70000);
    if (up) {
        CGEventPost(kCGHIDEventTap, up);
        CFRelease(up);
    }
    if (source) {
        CFRelease(source);
    }
}

static void V2PostScroll(CGPoint location, int32_t delta, NSInteger repeats) {
    CGEventSourceRef source = CGEventSourceCreate(kCGEventSourceStateCombinedSessionState);
    CGEventRef move = CGEventCreateMouseEvent(source, kCGEventMouseMoved, location, kCGMouseButtonLeft);
    if (move) {
        CGEventPost(kCGHIDEventTap, move);
        CFRelease(move);
    }
    usleep(70000);
    for (NSInteger index = 0; index < repeats; index++) {
        CGEventRef scroll = CGEventCreateScrollWheelEvent(
            source,
            kCGScrollEventUnitLine,
            1,
            delta
        );
        if (scroll) {
            CGEventSetLocation(scroll, location);
            CGEventPost(kCGHIDEventTap, scroll);
            CFRelease(scroll);
        }
        usleep(45000);
    }
    if (source) {
        CFRelease(source);
    }
}

static void V2PostMouseDrag(
    CGPoint start,
    CGPoint end,
    NSInteger steps,
    useconds_t stepDelay,
    useconds_t settleDelay,
    useconds_t afterDelay
) {
    CGEventSourceRef source = CGEventSourceCreate(kCGEventSourceStateCombinedSessionState);
    CGEventRef move = CGEventCreateMouseEvent(source, kCGEventMouseMoved, start, kCGMouseButtonLeft);
    CGEventRef down = CGEventCreateMouseEvent(source, kCGEventLeftMouseDown, start, kCGMouseButtonLeft);
    if (move) {
        CGEventPost(kCGHIDEventTap, move);
        CFRelease(move);
    }
    usleep(160000);
    if (down) {
        CGEventPost(kCGHIDEventTap, down);
        CFRelease(down);
    }
    usleep(MAX(120000, stepDelay * 4));
    for (NSInteger index = 1; index <= steps; index++) {
        CGFloat t = (CGFloat)index / (CGFloat)MAX(steps, 1);
        CGPoint point = CGPointMake(
            start.x + (end.x - start.x) * t,
            start.y + (end.y - start.y) * t
        );
        CGEventRef drag = CGEventCreateMouseEvent(
            source,
            kCGEventLeftMouseDragged,
            point,
            kCGMouseButtonLeft
        );
        if (drag) {
            CGEventPost(kCGHIDEventTap, drag);
            CFRelease(drag);
        }
        usleep(stepDelay);
    }
    usleep(settleDelay);
    CGEventRef up = CGEventCreateMouseEvent(source, kCGEventLeftMouseUp, end, kCGMouseButtonLeft);
    if (up) {
        CGEventPost(kCGHIDEventTap, up);
        CFRelease(up);
    }
    if (source) {
        CFRelease(source);
    }
    usleep(afterDelay);
}

static void V2PostFinderDrag(CGPoint start, CGPoint end) {
    V2PostMouseDrag(start, end, 26, 45000, 850000, 900000);
}

static void V2PostKeyEvent(CGKeyCode keyCode, BOOL down, CGEventFlags flags) {
    CGEventSourceRef source =
        CGEventSourceCreate(kCGEventSourceStateCombinedSessionState);
    CGEventRef event = CGEventCreateKeyboardEvent(source, keyCode, down);
    if (event) {
        CGEventSetFlags(event, flags);
        CGEventPost(kCGHIDEventTap, event);
        CFRelease(event);
    }
    if (source) {
        CFRelease(source);
    }
}

static void V2PostCommandChord(CGKeyCode keyCode) {
    V2PostKeyEvent(55, YES, kCGEventFlagMaskCommand);
    usleep(25000);
    V2PostKeyEvent(keyCode, YES, kCGEventFlagMaskCommand);
    usleep(45000);
    V2PostKeyEvent(keyCode, NO, kCGEventFlagMaskCommand);
    usleep(25000);
    V2PostKeyEvent(55, NO, 0);
    usleep(90000);
}

static void V2PostCommandA(void) {
    V2PostCommandChord(0);
}

static void V2PostBackspace(void) {
    V2PostKeyEvent(51, YES, 0);
    usleep(45000);
    V2PostKeyEvent(51, NO, 0);
    usleep(110000);
}

static void V2PostCommandF(void) {
    V2PostCommandChord(3);
}

static void V2PostTab(void) {
    V2PostKeyEvent(48, YES, 0);
    usleep(45000);
    V2PostKeyEvent(48, NO, 0);
    usleep(110000);
}

static void V2PostShiftArrow(BOOL right) {
    CGKeyCode keyCode = right ? 124 : 123;
    V2PostKeyEvent(56, YES, kCGEventFlagMaskShift);
    usleep(25000);
    V2PostKeyEvent(keyCode, YES, kCGEventFlagMaskShift);
    usleep(55000);
    V2PostKeyEvent(keyCode, NO, kCGEventFlagMaskShift);
    usleep(25000);
    V2PostKeyEvent(56, NO, 0);
    usleep(90000);
}

static void V2PostUnicodeText(NSString *text) {
    if (text.length == 0) {
        return;
    }
    CGEventSourceRef source =
        CGEventSourceCreate(kCGEventSourceStateCombinedSessionState);
    NSUInteger offset = 0;
    while (offset < text.length) {
        NSUInteger length = MIN((NSUInteger)20, text.length - offset);
        if (offset + length < text.length && length > 1) {
            unichar last = [text characterAtIndex:offset + length - 1];
            if (CFStringIsSurrogateHighCharacter(last)) {
                length--;
            }
        }
        UniChar buffer[20];
        [text getCharacters:buffer range:NSMakeRange(offset, length)];
        CGEventRef down = CGEventCreateKeyboardEvent(source, 0, YES);
        CGEventRef up = CGEventCreateKeyboardEvent(source, 0, NO);
        if (down) {
            CGEventKeyboardSetUnicodeString(down, (UniCharCount)length, buffer);
            CGEventPost(kCGHIDEventTap, down);
            CFRelease(down);
        }
        usleep(18000);
        if (up) {
            CGEventKeyboardSetUnicodeString(up, (UniCharCount)length, buffer);
            CGEventPost(kCGHIDEventTap, up);
            CFRelease(up);
        }
        usleep(22000);
        offset += length;
    }
    if (source) {
        CFRelease(source);
    }
}

static void V2PostPasteText(NSString *text) {
    if (text.length == 0) {
        return;
    }
    __block NSArray<NSPasteboardItem *> *backupItems = @[];
    V2RunOnMainSync(^{
        NSPasteboard *pasteboard = [NSPasteboard generalPasteboard];
        NSMutableArray<NSPasteboardItem *> *items = [NSMutableArray array];
        for (NSPasteboardItem *item in pasteboard.pasteboardItems ?: @[]) {
            NSPasteboardItem *copy = [[NSPasteboardItem alloc] init];
            for (NSPasteboardType type in item.types) {
                NSData *data = [item dataForType:type];
                if (data) {
                    [copy setData:data forType:type];
                }
            }
            if (copy.types.count > 0) {
                [items addObject:copy];
            }
        }
        backupItems = items.copy;
        [pasteboard clearContents];
        [pasteboard setString:text forType:NSPasteboardTypeString];
    });

    V2PostCommandChord(9);
    usleep(280000);

    V2RunOnMainSync(^{
        NSPasteboard *pasteboard = [NSPasteboard generalPasteboard];
        [pasteboard clearContents];
        if (backupItems.count > 0) {
            [pasteboard writeObjects:backupItems];
        }
    });
}

@interface SeratoUIAutomation ()
+ (NSRunningApplication *)seratoApp;
+ (BOOL)seratoWindowInfo:(CGRect *)outBounds windowID:(CGWindowID *)outWindowID;
+ (NSArray<NSDictionary *> *)recognizedTextWithError:(NSString **)error;
+ (NSArray<NSDictionary *> *)recognizedTextWithError:(NSString **)error
                                                crop:(CGRect)crop;
+ (NSArray<NSDictionary *> *)recognizedTextWithError:(NSString **)error
                                                crop:(CGRect)crop
                                               level:(VNRequestTextRecognitionLevel)level
                                           languages:(NSArray<NSString *> *)languages
                                   minimumTextHeight:(CGFloat)minimumTextHeight
                                     pixelsPerPoint:(CGFloat)pixelsPerPoint;
+ (void)scrollSidebarToTop:(CGRect)windowBounds;
+ (CGPoint)sidebarPointForBounds:(CGRect)windowBounds;
+ (NSDictionary *)findSidebarLine:(NSString *)target
                        inLines:(NSArray<NSDictionary *> *)lines
                      windowBounds:(CGRect)windowBounds;
+ (BOOL)dragFiles:(NSArray<NSString *> *)filePaths
            toPoint:(CGPoint)targetPoint
              error:(NSString **)error;
@end

@implementation SeratoUIAutomation

#pragma mark - Permissions

+ (BOOL)hasAccessibilityPermission {
    return AXIsProcessTrusted();
}

+ (BOOL)requestAccessibilityPermission {
    NSDictionary *options = @{(__bridge NSString *)kAXTrustedCheckOptionPrompt: @YES};
    return AXIsProcessTrustedWithOptions((__bridge CFDictionaryRef)options);
}

+ (BOOL)hasScreenCapturePermission {
    return CGPreflightScreenCaptureAccess();
}

+ (BOOL)requestScreenCapturePermission {
    return CGRequestScreenCaptureAccess();
}

#pragma mark - Serato process/window

+ (NSRunningApplication *)seratoApp {
    for (NSRunningApplication *app in
         [NSRunningApplication runningApplicationsWithBundleIdentifier:kSeratoBundleIdentifier]) {
        if (!app.isTerminated) {
            return app;
        }
    }
    return nil;
}

+ (BOOL)isSeratoRunning {
    return [self seratoApp] != nil;
}

+ (BOOL)isSeratoFrontmost {
    NSRunningApplication *front = [NSWorkspace sharedWorkspace].frontmostApplication;
    return [front.bundleIdentifier isEqualToString:kSeratoBundleIdentifier];
}

+ (BOOL)seratoWindowInfo:(CGRect *)outBounds windowID:(CGWindowID *)outWindowID {
    NSRunningApplication *app = [self seratoApp];
    if (!app) {
        return NO;
    }
    CFArrayRef windowList = CGWindowListCopyWindowInfo(
        kCGWindowListOptionOnScreenOnly | kCGWindowListExcludeDesktopElements,
        kCGNullWindowID
    );
    if (!windowList) {
        return NO;
    }
    NSArray<NSDictionary *> *windows = CFBridgingRelease(windowList);
    CGFloat bestArea = 0;
    CGRect bestBounds = CGRectZero;
    CGWindowID bestID = kCGNullWindowID;
    for (NSDictionary *window in windows) {
        if ([window[(__bridge NSString *)kCGWindowOwnerPID] intValue] != app.processIdentifier) {
            continue;
        }
        if ([window[(__bridge NSString *)kCGWindowLayer] intValue] != 0) {
            continue;
        }
        NSDictionary *boundsDictionary = window[(__bridge NSString *)kCGWindowBounds];
        CGRect bounds = CGRectZero;
        if (![boundsDictionary isKindOfClass:[NSDictionary class]]
            || !CGRectMakeWithDictionaryRepresentation(
                (__bridge CFDictionaryRef)boundsDictionary,
                &bounds
            )) {
            continue;
        }
        CGFloat area = bounds.size.width * bounds.size.height;
        if (area > bestArea && bounds.size.width >= 300 && bounds.size.height >= 220) {
            bestArea = area;
            bestBounds = bounds;
            bestID = [window[(__bridge NSString *)kCGWindowNumber] unsignedIntValue];
        }
    }
    if (bestArea <= 0 || bestID == kCGNullWindowID) {
        return NO;
    }
    if (outBounds) {
        *outBounds = bestBounds;
    }
    if (outWindowID) {
        *outWindowID = bestID;
    }
    return YES;
}

+ (void)activateSerato {
    NSRunningApplication *app = [self seratoApp];
    if (!app) {
        return;
    }
    V2RunOnMainSync(^{
        [app activateWithOptions:NSApplicationActivateAllWindows];
    });
    usleep(260000);
}

+ (void)dismissSeratoMenus {
    // Escape is also Serato's exit shortcut in some focus states. Do not inject
    // it blindly; callers open the needed view directly.
}

+ (BOOL)ensureSeratoReadyWithTimeout:(NSTimeInterval)timeout
                               error:(NSString **)error {
    if (![self hasAccessibilityPermission]) {
        if (error) *error = @"未开启辅助功能权限";
        return NO;
    }
    if (![self hasScreenCapturePermission]) {
        if (error) *error = @"未开启屏幕录制权限";
        return NO;
    }

    NSRunningApplication *app = [self seratoApp];
    BOOL launched = NO;
    if (!app) {
        NSString *seratoPath = V2ConfiguredSeratoAppPath();
        NSURL *url = [NSURL fileURLWithPath:seratoPath];
        if (![[NSFileManager defaultManager] fileExistsAtPath:seratoPath]) {
            if (error) *error = @"没有找到 Serato DJ Pro";
            return NO;
        }
        NSWorkspaceOpenConfiguration *configuration =
            [NSWorkspaceOpenConfiguration configuration];
        configuration.activates = YES;
        dispatch_semaphore_t semaphore = dispatch_semaphore_create(0);
        V2RunOnMainSync(^{
            [[NSWorkspace sharedWorkspace]
                openApplicationAtURL:url
                       configuration:configuration
                   completionHandler:^(NSRunningApplication *runningApp, NSError *openError) {
                dispatch_semaphore_signal(semaphore);
            }];
        });
        dispatch_semaphore_wait(
            semaphore,
            dispatch_time(DISPATCH_TIME_NOW, (int64_t)(6.0 * NSEC_PER_SEC))
        );
        launched = YES;
    }

    NSTimeInterval start = [NSDate timeIntervalSinceReferenceDate];
    if (launched) {
        usleep(5500000);
    }
    while ([NSDate timeIntervalSinceReferenceDate] - start < MAX(timeout, 8.0)) {
        if (![self seratoApp]) {
            usleep(500000);
            continue;
        }
        CGRect bounds = CGRectZero;
        CGWindowID windowID = kCGNullWindowID;
        if (![self seratoWindowInfo:&bounds windowID:&windowID]) {
            usleep(500000);
            continue;
        }
        NSString *ocrError = nil;
        NSArray<NSDictionary *> *lines = [self recognizedTextWithError:&ocrError];
        if (lines.count > 0) {
            NSDictionary *analyze = V2FindLine(lines, @"分析文件", nil);
            NSDictionary *crate = V2FindLine(lines, V2ConfiguredCrateName(), ^BOOL(NSDictionary *line) {
                NSRect rect = V2LineRect(line);
                return NSMidX(rect) < bounds.origin.x + bounds.size.width * 0.22
                    && NSMidY(rect) > bounds.origin.y + bounds.size.height * 0.35;
            });
            if (analyze || crate) {
                return YES;
            }
        }
        usleep(600000);
    }
    if (error) {
        *error = @"Serato 尚未准备好，无法读取曲库界面";
    }
    return NO;
}

#pragma mark - Screen capture + OCR

static BOOL V2ParseDeckBPMText(NSString *text, double *outValue) {
    NSString *source = [[(text ?: @"")
        stringByReplacingOccurrencesOfString:@"O" withString:@"0"]
        stringByReplacingOccurrencesOfString:@"o" withString:@"0"];
    source = [source stringByReplacingOccurrencesOfString:@"，" withString:@"."];
    source = [source stringByReplacingOccurrencesOfString:@"," withString:@"."];
    NSArray<NSString *> *tokens = [source
        componentsSeparatedByCharactersInSet:
            [NSCharacterSet whitespaceAndNewlineCharacterSet]];
    for (NSString *rawToken in tokens) {
        NSString *value = [rawToken
            stringByTrimmingCharactersInSet:
                [NSCharacterSet characterSetWithCharactersInString:
                    @"%()+[]{}"]];
        if (value.length < 2 || value.length > 6) {
            continue;
        }
        BOOL hasDot = NO;
        BOOL valid = YES;
        for (NSUInteger index = 0; index < value.length; index++) {
            unichar character = [value characterAtIndex:index];
            if (character >= '0' && character <= '9') {
                continue;
            }
            if (character == '.' && !hasDot) {
                hasDot = YES;
                continue;
            }
            valid = NO;
            break;
        }
        if (!valid) {
            continue;
        }
        double parsed = value.doubleValue;
        if (!isfinite(parsed)) {
            continue;
        }
        if (!hasDot && parsed > 300.0 && parsed <= 3000.0) {
            // Fast OCR often drops the decimal point (90.0 -> 900).
            parsed /= 10.0;
        }
        if (parsed < 40.0 || parsed > 300.0) {
            continue;
        }
        if (outValue) {
            *outValue = parsed;
        }
        return YES;
    }
    return NO;
}

static BOOL V2ParseDeckPitchText(NSString *text, double *outValue) {
    NSString *value = [[[(text ?: @"")
        stringByReplacingOccurrencesOfString:@"O" withString:@"0"]
        stringByReplacingOccurrencesOfString:@"o" withString:@"0"]
        stringByReplacingOccurrencesOfString:@"，" withString:@"."];
    value = [value stringByReplacingOccurrencesOfString:@"," withString:@"."];
    value = [value stringByReplacingOccurrencesOfString:@" " withString:@""];
    value = [value stringByReplacingOccurrencesOfString:@"\t" withString:@""];
    value = [value stringByReplacingOccurrencesOfString:@"\n" withString:@""];
    if (![value hasSuffix:@"%"]) {
        return NO;
    }
    value = [value substringToIndex:value.length - 1];
    if (value.length == 0) {
        return NO;
    }
    NSUInteger offset = 0;
    unichar first = [value characterAtIndex:0];
    if (first == '+' || first == '-') {
        offset = 1;
    }
    if (offset >= value.length) {
        return NO;
    }
    BOOL hasDot = NO;
    for (NSUInteger index = offset; index < value.length; index++) {
        unichar character = [value characterAtIndex:index];
        if (character >= '0' && character <= '9') {
            continue;
        }
        if (character == '.' && !hasDot) {
            hasDot = YES;
            continue;
        }
        return NO;
    }
    double parsed = value.doubleValue;
    if (!isfinite(parsed)) {
        return NO;
    }
    if (fabs(parsed) > 50.0 && fabs(parsed) <= 500.0) {
        parsed /= 10.0;
    }
    if (fabs(parsed) > 50.0) {
        return NO;
    }
    if (outValue) {
        *outValue = parsed;
    }
    return YES;
}

static CGImageRef V2DownscaledImage(
    CGImageRef image,
    CGSize sourcePointSize,
    CGFloat pixelsPerPoint
) {
    if (!image || pixelsPerPoint <= 0.0) {
        return NULL;
    }
    size_t sourceWidth = CGImageGetWidth(image);
    size_t sourceHeight = CGImageGetHeight(image);
    if (sourceWidth == 0 || sourceHeight == 0) {
        return NULL;
    }
    double targetWidth = MAX(1.0, sourcePointSize.width * pixelsPerPoint);
    double targetHeight = MAX(1.0, sourcePointSize.height * pixelsPerPoint);
    double scale = MIN(1.0, MIN(targetWidth / sourceWidth,
                                targetHeight / sourceHeight));
    if (scale >= 0.999) {
        return NULL;
    }
    size_t width = MAX(1, (size_t)llround(sourceWidth * scale));
    size_t height = MAX(1, (size_t)llround(sourceHeight * scale));
    CGColorSpaceRef colorSpace = CGColorSpaceCreateDeviceRGB();
    CGContextRef context = CGBitmapContextCreate(
        NULL,
        width,
        height,
        8,
        0,
        colorSpace,
        kCGImageAlphaPremultipliedLast | kCGBitmapByteOrder32Big
    );
    CGColorSpaceRelease(colorSpace);
    if (!context) {
        return NULL;
    }
    CGContextSetInterpolationQuality(context, kCGInterpolationHigh);
    CGContextDrawImage(context, CGRectMake(0, 0, width, height), image);
    CGImageRef scaled = CGBitmapContextCreateImage(context);
    CGContextRelease(context);
    return scaled;
}

+ (NSArray<NSDictionary *> *)recognizedTextWithError:(NSString **)error {
    return [self recognizedTextWithError:error
                                    crop:CGRectMake(0.0, 0.0, 1.0, 1.0)
                                   level:VNRequestTextRecognitionLevelAccurate
                               languages:@[@"zh-Hans", @"en-US"]
                       minimumTextHeight:0.0
                         pixelsPerPoint:0.0];
}

+ (NSArray<NSDictionary *> *)recognizedTextWithError:(NSString **)error
                                                crop:(CGRect)crop {
    return [self recognizedTextWithError:error
                                    crop:crop
                                   level:VNRequestTextRecognitionLevelAccurate
                               languages:@[@"zh-Hans", @"en-US"]
                       minimumTextHeight:0.0
                         pixelsPerPoint:0.0];
}

+ (NSArray<NSDictionary *> *)recognizedTextWithError:(NSString **)error
                                                crop:(CGRect)crop
                                               level:(VNRequestTextRecognitionLevel)level
                                           languages:(NSArray<NSString *> *)languages
                                   minimumTextHeight:(CGFloat)minimumTextHeight
                                     pixelsPerPoint:(CGFloat)pixelsPerPoint {
    if (![self hasScreenCapturePermission]) {
        if (error) *error = @"未开启屏幕录制权限";
        return nil;
    }
    CGRect windowBounds = CGRectZero;
    CGWindowID windowID = kCGNullWindowID;
    if (![self seratoWindowInfo:&windowBounds windowID:&windowID]) {
        if (error) *error = @"无法定位 Serato 窗口";
        return nil;
    }

    CGRect normalizedCrop = CGRectIntersection(
        crop,
        CGRectMake(0.0, 0.0, 1.0, 1.0)
    );
    if (CGRectIsNull(normalizedCrop)
        || normalizedCrop.size.width <= 0.0
        || normalizedCrop.size.height <= 0.0) {
        if (error) *error = @"无效的 Serato OCR 区域";
        return nil;
    }
    CGRect captureRect = CGRectMake(
        windowBounds.origin.x + normalizedCrop.origin.x * windowBounds.size.width,
        windowBounds.origin.y + normalizedCrop.origin.y * windowBounds.size.height,
        normalizedCrop.size.width * windowBounds.size.width,
        normalizedCrop.size.height * windowBounds.size.height
    );
    BOOL fullWindow = CGRectEqualToRect(
        normalizedCrop,
        CGRectMake(0.0, 0.0, 1.0, 1.0)
    );
    CGImageRef image = CGWindowListCreateImage(
        fullWindow ? CGRectNull : captureRect,
        kCGWindowListOptionIncludingWindow,
        windowID,
        kCGWindowImageBoundsIgnoreFraming | kCGWindowImageBestResolution
    );
    if (!image) {
        if (error) *error = @"无法截取 Serato 窗口";
        return nil;
    }
    CGImageRef scaled = V2DownscaledImage(
        image,
        captureRect.size,
        pixelsPerPoint
    );
    if (scaled) {
        CGImageRelease(image);
        image = scaled;
    }

    VNRecognizeTextRequest *request = [[VNRecognizeTextRequest alloc] init];
    request.recognitionLevel = level;
    request.recognitionLanguages = languages;
    request.usesLanguageCorrection = NO;
    request.automaticallyDetectsLanguage = NO;
    request.minimumTextHeight = minimumTextHeight;
    VNImageRequestHandler *handler = [[VNImageRequestHandler alloc]
        initWithCGImage:image
                options:@{}];
    NSError *visionError = nil;
    BOOL performed = [handler performRequests:@[request] error:&visionError];
    CGImageRelease(image);
    if (!performed) {
        if (error) *error = visionError.localizedDescription ?: @"Serato OCR 失败";
        return nil;
    }

    NSMutableArray<NSDictionary *> *lines = [NSMutableArray array];
    for (VNRecognizedTextObservation *observation in request.results ?: @[]) {
        VNRecognizedText *candidate = [observation topCandidates:1].firstObject;
        if (candidate.string.length == 0) {
            continue;
        }
        CGRect normalized = observation.boundingBox;
        CGRect fullNormalized = CGRectMake(
            normalizedCrop.origin.x
                + normalized.origin.x * normalizedCrop.size.width,
            normalizedCrop.origin.y
                + (1.0 - normalized.origin.y - normalized.size.height)
                * normalizedCrop.size.height,
            normalized.size.width * normalizedCrop.size.width,
            normalized.size.height * normalizedCrop.size.height
        );
        NSRect screenRect = NSMakeRect(
            windowBounds.origin.x
                + fullNormalized.origin.x * windowBounds.size.width,
            windowBounds.origin.y
                + fullNormalized.origin.y
                * windowBounds.size.height,
            fullNormalized.size.width * windowBounds.size.width,
            fullNormalized.size.height * windowBounds.size.height
        );
        [lines addObject:@{
            @"text": candidate.string,
            @"x": @(screenRect.origin.x),
            @"y": @(screenRect.origin.y),
            @"w": @(screenRect.size.width),
            @"h": @(screenRect.size.height),
        }];
    }
    return lines;
}

static NSDictionary<NSString *, NSNumber *> *V2ParseLiveDeckState(
    NSArray<NSDictionary *> *lines,
    CGRect windowBounds,
    NSUInteger deckMask
) {
    CGFloat leftBpmHeight = 0.0;
    CGFloat rightBpmHeight = 0.0;
    CGFloat leftPitchHeight = 0.0;
    CGFloat rightPitchHeight = 0.0;
    double leftBpm = 0.0;
    double rightBpm = 0.0;
    double leftPitch = 0.0;
    double rightPitch = 0.0;
    for (NSDictionary *line in lines) {
        NSRect rect = V2LineRect(line);
        CGFloat relativeX =
            (NSMidX(rect) - windowBounds.origin.x)
            / MAX(windowBounds.size.width, 1.0);
        CGFloat relativeY =
            (NSMidY(rect) - windowBounds.origin.y)
            / MAX(windowBounds.size.height, 1.0);
        if (relativeY < 0.025 || relativeY > 0.25
            || relativeX < 0.32 || relativeX > 0.64) {
            continue;
        }
        BOOL left = relativeX < 0.5;
        if ((left && !(deckMask & 1)) || (!left && !(deckMask & 2))) {
            continue;
        }
        double parsed = 0.0;
        if (V2ParseDeckBPMText(line[@"text"], &parsed)) {
            if (rect.size.height < windowBounds.size.height * 0.011) {
                continue;
            }
            if (left && rect.size.height > leftBpmHeight) {
                leftBpmHeight = rect.size.height;
                leftBpm = parsed;
            } else if (!left && rect.size.height > rightBpmHeight) {
                rightBpmHeight = rect.size.height;
                rightBpm = parsed;
            }
        } else if (V2ParseDeckPitchText(line[@"text"], &parsed)) {
            if (rect.size.height < windowBounds.size.height * 0.008) {
                continue;
            }
            if (left && rect.size.height > leftPitchHeight) {
                leftPitchHeight = rect.size.height;
                leftPitch = parsed;
            } else if (!left && rect.size.height > rightPitchHeight) {
                rightPitchHeight = rect.size.height;
                rightPitch = parsed;
            }
        }
    }

    NSMutableDictionary<NSString *, NSNumber *> *result =
        [NSMutableDictionary dictionary];
    if (leftBpm > 0.0) {
        result[@"left_bpm"] = @(leftBpm);
        if (leftPitchHeight > 0.0) {
            result[@"left_pitch_percent"] = @(leftPitch);
        }
    }
    if (rightBpm > 0.0) {
        result[@"right_bpm"] = @(rightBpm);
        if (rightPitchHeight > 0.0) {
            result[@"right_pitch_percent"] = @(rightPitch);
        }
    }
    return result;
}

+ (NSDictionary<NSString *, NSNumber *> *)sampleLiveDeckStateWithError:
    (NSString **)error {
    return [self sampleLiveDeckStateForDeckMask:3 error:error];
}

+ (NSDictionary<NSString *, NSNumber *> *)sampleLiveDeckStateForDeckMask:
        (NSUInteger)deckMask
                                                       error:
    (NSString **)error {
    if (![self hasScreenCapturePermission]) {
        if (error) *error = @"未开启屏幕录制权限";
        return nil;
    }
    if (![self isSeratoRunning]) {
        return @{};
    }
    deckMask &= 3;
    if (deckMask == 0) {
        return @{};
    }
    CGRect windowBounds = CGRectZero;
    CGWindowID windowID = kCGNullWindowID;
    if (![self seratoWindowInfo:&windowBounds windowID:&windowID]) {
        if (error) *error = @"无法定位 Serato 窗口";
        return nil;
    }
    CGRect liveCrop = CGRectMake(0.375, 0.06, 0.24, 0.12);
    NSArray<NSDictionary *> *lines = [self
        recognizedTextWithError:error
        crop:liveCrop
        level:VNRequestTextRecognitionLevelAccurate
        languages:@[@"en-US"]
        minimumTextHeight:0.0
        pixelsPerPoint:1.5];
    if (!lines) {
        return nil;
    }
    return V2ParseLiveDeckState(lines, windowBounds, deckMask);
}

#pragma mark - Crate navigation

+ (CGPoint)sidebarPointForBounds:(CGRect)windowBounds {
    return CGPointMake(
        windowBounds.origin.x + windowBounds.size.width * 0.08,
        windowBounds.origin.y + windowBounds.size.height * 0.80
    );
}

+ (void)scrollSidebarToTop:(CGRect)windowBounds {
    CGPoint point = [self sidebarPointForBounds:windowBounds];
    V2PostScroll(point, 30, 16);
    usleep(260000);
}

+ (NSDictionary *)findSidebarLine:(NSString *)target
                        inLines:(NSArray<NSDictionary *> *)lines
                     windowBounds:(CGRect)windowBounds {
    return V2FindLine(lines, target, ^BOOL(NSDictionary *line) {
        NSRect rect = V2LineRect(line);
        CGFloat midX = NSMidX(rect);
        CGFloat midY = NSMidY(rect);
        return midX >= windowBounds.origin.x
            && midX <= windowBounds.origin.x + windowBounds.size.width * 0.22
            && midY >= windowBounds.origin.y + windowBounds.size.height * 0.32
            && midY <= windowBounds.origin.y + windowBounds.size.height;
    });
}

+ (BOOL)findCratePoint:(NSString *)crateName
            parentName:(NSString *)parentName
        parentExpanded:(BOOL)parentExpanded
                  point:(CGPoint *)outPoint
                  error:(NSString **)error {
    if (![self hasAccessibilityPermission] || ![self hasScreenCapturePermission]) {
        if (error) *error = @"缺少辅助功能或屏幕录制权限";
        return NO;
    }
    if (![self isSeratoRunning]) {
        if (error) *error = @"Serato 未运行";
        return NO;
    }
    [self activateSerato];
    CGRect windowBounds = CGRectZero;
    CGWindowID windowID = kCGNullWindowID;
    if (![self seratoWindowInfo:&windowBounds windowID:&windowID]) {
        if (error) *error = @"无法定位 Serato 窗口";
        return NO;
    }

    [self scrollSidebarToTop:windowBounds];
    NSString *lastSignature = @"";
    NSInteger stableCount = 0;
    for (NSInteger step = 0; step < 22; step++) {
        NSString *captureError = nil;
        NSArray<NSDictionary *> *lines = [self recognizedTextWithError:&captureError];
        if (!lines) {
            if (error) *error = captureError ?: @"无法识别 Serato 窗口";
            return NO;
        }
        NSDictionary *match = [self findSidebarLine:crateName
                                           inLines:lines
                                      windowBounds:windowBounds];
        if (match) {
            NSRect rect = V2LineRect(match);
            if (outPoint) {
                *outPoint = CGPointMake(NSMidX(rect), NSMidY(rect));
            }
            return YES;
        }
        NSMutableArray<NSString *> *visible = [NSMutableArray array];
        for (NSDictionary *line in lines) {
            NSRect rect = V2LineRect(line);
            if (NSMidX(rect) < windowBounds.origin.x + windowBounds.size.width * 0.22
                && NSMidY(rect) > windowBounds.origin.y + windowBounds.size.height * 0.32) {
                [visible addObject:V2CompactText(line[@"text"] ?: @"")];
            }
        }
        [visible sortUsingSelector:@selector(compare:)];
        NSString *signature = [visible componentsJoinedByString:@"|"];
        if ([signature isEqualToString:lastSignature]) {
            stableCount++;
            if (stableCount >= 2) {
                break;
            }
        } else {
            lastSignature = signature;
            stableCount = 0;
        }
        CGPoint sidePoint = [self sidebarPointForBounds:windowBounds];
        V2PostScroll(sidePoint, -9, 1);
        usleep(260000);
    }

    if (parentName.length > 0 && !parentExpanded) {
        [self scrollSidebarToTop:windowBounds];
        for (NSInteger step = 0; step < 16; step++) {
            NSArray<NSDictionary *> *lines = [self recognizedTextWithError:nil];
            NSDictionary *parentLine = [self findSidebarLine:parentName
                                                     inLines:lines
                                                windowBounds:windowBounds];
            if (parentLine) {
                NSRect rect = V2LineRect(parentLine);
                CGPoint arrowPoint = CGPointMake(
                    MAX(windowBounds.origin.x + 8, rect.origin.x - 22),
                    NSMidY(rect)
                );
                V2PostMouseClick(arrowPoint);
                usleep(500000);
                return [self findCratePoint:crateName
                                 parentName:parentName
                             parentExpanded:YES
                                      point:outPoint
                                      error:error];
            }
            V2PostScroll([self sidebarPointForBounds:windowBounds], -9, 1);
            usleep(260000);
        }
    }
    if (error) {
        *error = [NSString stringWithFormat:@"未在 Serato 侧栏找到 Crate：%@", crateName];
    }
    return NO;
}

#pragma mark - Finder drag/drop

+ (BOOL)dragFiles:(NSArray<NSString *> *)filePaths
            toPoint:(CGPoint)targetPoint
              error:(NSString **)error {
    if (filePaths.count == 0) {
        if (error) *error = @"没有可拖入 Serato 的歌曲";
        return NO;
    }
    NSArray<NSURL *> *urls = ({
        NSMutableArray<NSURL *> *items = [NSMutableArray array];
        for (NSString *path in filePaths) {
            [items addObject:[NSURL fileURLWithPath:path]];
        }
        items.copy;
    });

    V2RunOnMainSync(^{
        [[NSWorkspace sharedWorkspace] activateFileViewerSelectingURLs:urls];
    });
    usleep(850000);

    NSRunningApplication *finder =
        [NSRunningApplication runningApplicationsWithBundleIdentifier:@"com.apple.finder"].firstObject;
    if (!finder) {
        if (error) *error = @"无法打开访达";
        return NO;
    }
    AXUIElementRef finderApp = AXUIElementCreateApplication(finder.processIdentifier);
    if (!finderApp) {
        if (error) *error = @"无法读取访达窗口";
        return NO;
    }
    AXUIElementRef chosenWindow = NULL;
    id chosenWindowOwner = nil;
    NSArray *selectedRows = nil;
    CFTypeRef focusedValue = NULL;
    if (AXUIElementCopyAttributeValue(
            finderApp,
            kAXFocusedWindowAttribute,
            &focusedValue
        ) == kAXErrorSuccess
        && focusedValue) {
        id focusedObject = CFBridgingRelease(focusedValue);
        AXUIElementRef focused = (__bridge AXUIElementRef)focusedObject;
        NSMutableArray *rows = [NSMutableArray array];
        NSMutableArray<NSValue *> *frames = [NSMutableArray array];
        V2FindSelectedRowInWindow(focused, rows, frames);
        if (rows.count > 0) {
            chosenWindow = focused;
            chosenWindowOwner = focusedObject;
            selectedRows = rows;
        }
    }
    if (!chosenWindow) {
        CFTypeRef windowsValue = NULL;
        if (AXUIElementCopyAttributeValue(
                finderApp,
                kAXWindowsAttribute,
                &windowsValue
            ) == kAXErrorSuccess
            && windowsValue) {
            NSArray *windows = CFBridgingRelease(windowsValue);
            for (id windowObject in windows) {
                AXUIElementRef window = (__bridge AXUIElementRef)windowObject;
                NSMutableArray *rows = [NSMutableArray array];
                NSMutableArray<NSValue *> *frames = [NSMutableArray array];
                V2FindSelectedRowInWindow(window, rows, frames);
                if (rows.count > 0) {
                    chosenWindow = window;
                    chosenWindowOwner = windowObject;
                    selectedRows = rows;
                    break;
                }
            }
        }
    }
    CFRelease(finderApp);
    if (!chosenWindow || selectedRows.count == 0) {
        if (error) *error = @"访达没有选中待导入的歌曲";
        return NO;
    }

    CGRect seratoBounds = CGRectZero;
    CGWindowID seratoWindowID = kCGNullWindowID;
    [self seratoWindowInfo:&seratoBounds windowID:&seratoWindowID];
    CGRect finderFrame = CGRectZero;
    V2AXGetFrame(chosenWindow, &finderFrame);
    CGRect originalFinderFrame = finderFrame;
    CGFloat finderWidth = MIN(620.0, MAX(420.0, seratoBounds.size.width * 0.45));
    CGFloat finderHeight = MIN(470.0, MAX(320.0, seratoBounds.size.height * 0.48));
    BOOL targetOnLeft = targetPoint.x < NSMidX(seratoBounds);
    CGFloat finderX = targetOnLeft
        ? seratoBounds.origin.x + seratoBounds.size.width - finderWidth - 20.0
        : seratoBounds.origin.x + 20.0;
    CGRect desiredFinderFrame = CGRectMake(
        finderX,
        seratoBounds.origin.y + 42.0,
        finderWidth,
        finderHeight
    );
    V2AXSetFrame(chosenWindow, desiredFinderFrame);
    usleep(350000);
    V2AXGetFrame(chosenWindow, &finderFrame);

    // Refresh the selected rows after resizing the Finder window.
    NSMutableArray *rows = [NSMutableArray array];
    NSMutableArray<NSValue *> *frames = [NSMutableArray array];
    V2FindSelectedRowInWindow(chosenWindow, rows, frames);
    if (rows.count == 0) {
        if (error) *error = @"访达选中项已消失";
        return NO;
    }

    NSUInteger chosenIndex = 0;
    BOOL foundVisible = NO;
    for (NSUInteger index = 0; index < frames.count; index++) {
        NSRect rowRect = frames[index].rectValue;
        if (rowRect.origin.y >= finderFrame.origin.y + 42
            && NSMaxY(rowRect) <= NSMaxY(finderFrame) - 8) {
            chosenIndex = index;
            foundVisible = YES;
            break;
        }
    }
    AXUIElementRef selectedRow = (__bridge AXUIElementRef)rows[chosenIndex];
    if (!foundVisible) {
        AXUIElementPerformAction(selectedRow, CFSTR("AXScrollToVisible"));
        usleep(300000);
        V2FindSelectedRowInWindow(chosenWindow, rows, frames);
        if (rows.count == 0) {
            if (error) *error = @"无法定位访达选中歌曲";
            return NO;
        }
        selectedRow = (__bridge AXUIElementRef)rows[0];
    }

    CGRect selectedRowRect = CGRectZero;
    V2AXGetFrame(selectedRow, &selectedRowRect);
    CGPoint sourcePoint = CGPointMake(
        selectedRowRect.origin.x + MIN(100.0, selectedRowRect.size.width * 0.2),
        NSMidY(selectedRowRect)
    );
    NSDictionary *textInfo = V2FindFirstTextDescendant(selectedRow, 0);
    if (textInfo[@"frame"]) {
        NSRect textRect = [textInfo[@"frame"] rectValue];
        sourcePoint = CGPointMake(NSMidX(textRect), NSMidY(textRect));
    }
    if (!NSPointInRect(NSPointFromCGPoint(sourcePoint), NSRectFromCGRect(finderFrame))) {
        sourcePoint = CGPointMake(
            finderFrame.origin.x + MIN(130.0, finderFrame.size.width * 0.3),
            finderFrame.origin.y + 72.0
        );
    }

    V2RunOnMainSync(^{
        [finder activateWithOptions:NSApplicationActivateAllWindows];
    });
    usleep(350000);
    if (![NSWorkspace sharedWorkspace].frontmostApplication.bundleIdentifier
        || ![[NSWorkspace sharedWorkspace].frontmostApplication.bundleIdentifier
             isEqualToString:@"com.apple.finder"]) {
        V2PostMouseClick(CGPointMake(
            finderFrame.origin.x + MIN(160.0, finderFrame.size.width * 0.35),
            finderFrame.origin.y + 12.0
        ));
        usleep(300000);
    }

    V2PostFinderDrag(sourcePoint, targetPoint);
    V2AXSetFrame(chosenWindow, originalFinderFrame);
    (void)chosenWindowOwner;
    return YES;
}

+ (BOOL)dragFiles:(NSArray<NSString *> *)filePaths
      toCrateName:(NSString *)crateName
       parentName:(NSString *)parentName
   parentExpanded:(BOOL)parentExpanded
            error:(NSString **)error {
    CGPoint targetPoint = CGPointZero;
    if (![self findCratePoint:crateName
                   parentName:parentName
               parentExpanded:parentExpanded
                        point:&targetPoint
                        error:error]) {
        return NO;
    }
    if (![self dragFiles:filePaths toPoint:targetPoint error:error]) {
        return NO;
    }
    [self activateSerato];
    usleep(250000);
    return YES;
}

+ (BOOL)loadTrackFromFilePath:(NSString *)filePath
                       toDeck:(NSInteger)deck
                        error:(NSString **)error {
    NSString *path = [(filePath ?: @"")
        stringByTrimmingCharactersInSet:
            [NSCharacterSet whitespaceAndNewlineCharacterSet]];
    if (path.length == 0
        || ![[NSFileManager defaultManager] fileExistsAtPath:path]) {
        if (error) *error = @"推荐歌曲文件不存在";
        return NO;
    }
    if (deck < 1 || deck > 4) {
        if (error) *error = @"目标 Deck 必须是 D1、D2、D3 或 D4";
        return NO;
    }
    if (![self hasAccessibilityPermission]) {
        if (error) *error = @"未开启辅助功能权限";
        return NO;
    }
    if (![self isSeratoRunning]) {
        if (error) *error = @"Serato DJ Pro 未运行";
        return NO;
    }

    NSString *fileStem = [[path lastPathComponent]
        stringByDeletingPathExtension];
    NSString *query = fileStem.length >= 4
        ? fileStem
        : [[fileStem stringByAppendingString:@" "]
            stringByTrimmingCharactersInSet:
                [NSCharacterSet whitespaceAndNewlineCharacterSet]];
    if (query.length == 0) {
        if (error) *error = @"歌曲文件名无效";
        return NO;
    }
    return [self loadTrackWithSearchTerm:query toDeck:deck error:error];
}

+ (BOOL)dragSeratoTracks:(NSArray<NSString *> *)searchTerms
             toCrateName:(NSString *)crateName
              parentName:(NSString *)parentName
          parentExpanded:(BOOL)parentExpanded
                   error:(NSString **)error {
    if (searchTerms.count == 0) {
        if (error) *error = @"没有可归类的歌曲";
        return NO;
    }
    [self dismissSeratoMenus];
    if (![self selectCrateNamed:V2ConfiguredCrateName()
                     parentName:nil
                 parentExpanded:YES
                          error:error]) {
        return NO;
    }
    CGPoint targetPoint = CGPointZero;
    if (![self findCratePoint:crateName
                   parentName:parentName
               parentExpanded:parentExpanded
                        point:&targetPoint
                        error:error]) {
        return NO;
    }

    [self activateSerato];
    CGRect bounds = CGRectZero;
    CGWindowID windowID = kCGNullWindowID;
    if (![self seratoWindowInfo:&bounds windowID:&windowID]) {
        if (error) *error = @"无法定位 Serato 窗口";
        return NO;
    }
    CGPoint searchPoint = CGPointMake(
        bounds.origin.x + bounds.size.width * 0.91,
        bounds.origin.y + bounds.size.height * 0.56
    );

    NSInteger dragged = 0;
    for (NSString *rawTerm in searchTerms) {
        NSString *term = [rawTerm
            stringByTrimmingCharactersInSet:
                [NSCharacterSet whitespaceAndNewlineCharacterSet]];
        if (term.length == 0) {
            continue;
        }
        [self activateSerato];
        usleep(180000);
        if (![self seratoWindowInfo:&bounds windowID:&windowID]) {
            if (error) *error = @"无法定位 Serato 窗口";
            return NO;
        }
        V2PostMouseClick(searchPoint);
        usleep(260000);
        V2PostCommandA();
        V2PostUnicodeText(term);
        usleep(800000);

        CGPoint sourcePoint = CGPointMake(
            bounds.origin.x + bounds.size.width * 0.49,
            bounds.origin.y + bounds.size.height * 0.655
        );
        V2PostFinderDrag(sourcePoint, targetPoint);
        usleep(450000);
        dragged++;
    }

    [self activateSerato];
    V2PostMouseClick(searchPoint);
    usleep(180000);
    V2PostCommandA();
    V2PostBackspace();
    usleep(300000);
    return dragged > 0;
}

+ (BOOL)loadTrackWithSearchTerm:(NSString *)searchTerm
                         toDeck:(NSInteger)deck
                          error:(NSString **)error {
    NSString *term = [(searchTerm ?: @"")
        stringByTrimmingCharactersInSet:
            [NSCharacterSet whitespaceAndNewlineCharacterSet]];
    if (term.length == 0) {
        if (error) *error = @"歌曲没有可用于加载的定位信息";
        return NO;
    }
    if (deck < 1 || deck > 4) {
        if (error) *error = @"目标 Deck 必须是 D1、D2、D3 或 D4";
        return NO;
    }
    if (![self hasAccessibilityPermission]) {
        if (error) *error = @"未开启辅助功能权限";
        return NO;
    }
    if (![self isSeratoRunning]) {
        if (error) *error = @"Serato DJ Pro 未运行";
        return NO;
    }

    BOOL leftDeck = (deck == 1 || deck == 3);

    [self activateSerato];
    usleep(260000);
    V2PostCommandF();
    usleep(220000);
    V2PostCommandA();
    V2PostBackspace();
    V2PostPasteText(term);
    usleep(750000);

    usleep(180000);
    V2PostTab();
    usleep(180000);
    V2PostShiftArrow(!leftDeck);
    usleep(900000);
    V2PostCommandF();
    usleep(120000);
    V2PostCommandA();
    V2PostBackspace();
    usleep(120000);
    return YES;
}

#pragma mark - Toolbar actions

+ (BOOL)clickAnalyzeFilesWithError:(NSString **)error {
    [self activateSerato];
    CGRect windowBounds = CGRectZero;
    CGWindowID windowID = kCGNullWindowID;
    if (![self seratoWindowInfo:&windowBounds windowID:&windowID]) {
        if (error) *error = @"无法定位 Serato 窗口";
        return NO;
    }
    NSArray<NSDictionary *> *lines = [self recognizedTextWithError:error];
    if (!lines) {
        return NO;
    }
    NSDictionary *line = V2FindLine(lines, @"分析文件", ^BOOL(NSDictionary *candidate) {
        NSRect rect = V2LineRect(candidate);
        return NSMidX(rect) > windowBounds.origin.x + windowBounds.size.width * 0.18
            && NSMidX(rect) < windowBounds.origin.x + windowBounds.size.width * 0.48
            && NSMidY(rect) > windowBounds.origin.y + windowBounds.size.height * 0.35;
    });
    if (!line) {
        if (error) *error = @"未找到 Serato 的“分析文件”按钮";
        return NO;
    }
    NSRect rect = V2LineRect(line);
    V2PostMouseClick(CGPointMake(NSMidX(rect), NSMidY(rect)));
    usleep(450000);
    return YES;
}

+ (BOOL)ensureAllLibraryViewWithError:(NSString **)error {
    [self activateSerato];
    CGRect windowBounds = CGRectZero;
    CGWindowID windowID = kCGNullWindowID;
    if (![self seratoWindowInfo:&windowBounds windowID:&windowID]) {
        if (error) *error = @"无法定位 Serato 窗口";
        return NO;
    }
    NSArray<NSDictionary *> *lines = [self recognizedTextWithError:error];
    if (!lines) {
        return NO;
    }
    NSDictionary *line = V2FindLine(lines, @"全部", ^BOOL(NSDictionary *candidate) {
        NSRect rect = V2LineRect(candidate);
        return NSMidX(rect) > windowBounds.origin.x + windowBounds.size.width * 0.55
            && NSMidY(rect) > windowBounds.origin.y + windowBounds.size.height * 0.35;
    });
    if (line) {
        NSRect rect = V2LineRect(line);
        CGPoint point = CGPointMake(
            rect.origin.x + MIN(18.0, rect.size.width * 0.25),
            NSMidY(rect)
        );
        V2PostMouseClick(point);
        usleep(450000);
    }
    return YES;
}

+ (BOOL)triggerRescanFileInfoWithError:(NSString **)error {
    [self activateSerato];
    CGRect windowBounds = CGRectZero;
    CGWindowID windowID = kCGNullWindowID;
    if (![self seratoWindowInfo:&windowBounds windowID:&windowID]) {
        if (error) *error = @"无法定位 Serato 窗口";
        return NO;
    }
    NSArray<NSDictionary *> *lines = [self recognizedTextWithError:error];
    if (!lines) {
        return NO;
    }
    NSDictionary *filesTab = V2FindLine(lines, @"文件", ^BOOL(NSDictionary *candidate) {
        NSRect rect = V2LineRect(candidate);
        return NSMidX(rect) > windowBounds.origin.x + windowBounds.size.width * 0.58
            && NSMidY(rect) > windowBounds.origin.y + windowBounds.size.height * 0.32;
    });
    if (!filesTab) {
        if (error) *error = @"未找到 Serato 的“文件”标签";
        return NO;
    }
    NSRect filesRect = V2LineRect(filesTab);
    V2PostMouseClick(CGPointMake(NSMidX(filesRect), NSMidY(filesRect)));
    usleep(650000);

    lines = [self recognizedTextWithError:error];
    if (!lines) {
        return NO;
    }
    NSDictionary *rescan = V2FindLine(lines, @"重新扫描文件信息", nil);
    if (!rescan) {
        if (error) *error = @"未找到“重新扫描文件信息”按钮";
        return NO;
    }
    NSRect rescanRect = V2LineRect(rescan);
    V2PostMouseClick(CGPointMake(NSMidX(rescanRect), NSMidY(rescanRect)));
    usleep(550000);
    [self ensureAllLibraryViewWithError:nil];
    return YES;
}

+ (BOOL)selectCrateNamed:(NSString *)crateName
              parentName:(NSString *)parentName
          parentExpanded:(BOOL)parentExpanded
                   error:(NSString **)error {
    CGPoint point = CGPointZero;
    if (![self findCratePoint:crateName
                   parentName:parentName
               parentExpanded:parentExpanded
                        point:&point
                        error:error]) {
        return NO;
    }
    V2PostMouseClick(point);
    usleep(450000);
    return YES;
}

@end
