#import <Cocoa/Cocoa.h>
#import <ApplicationServices/ApplicationServices.h>
#import <signal.h>
#import <sqlite3.h>
#import <unistd.h>
#import "SeratoUIAutomation.h"

static NSString * const kSeratoBundleID = @"com.serato.seratodj";

static void EmitJSON(NSDictionary *payload) {
    NSData *data = [NSJSONSerialization dataWithJSONObject:payload options:0 error:nil];
    if (!data) {
        printf("{\"ok\":false,\"reason\":\"json_failed\"}\n");
        return;
    }
    NSString *text = [[NSString alloc] initWithData:data encoding:NSUTF8StringEncoding];
    printf("%s\n", text.UTF8String ?: "{}");
}

static NSRunningApplication *SeratoApp(void) {
    for (NSRunningApplication *app in
         [NSRunningApplication runningApplicationsWithBundleIdentifier:kSeratoBundleID]) {
        if (!app.isTerminated) {
            return app;
        }
    }
    return nil;
}

static BOOL ProcessAlive(pid_t pid) {
    if (pid <= 0) {
        return NO;
    }
    return kill(pid, 0) == 0 || errno == EPERM;
}

static NSArray<NSString *> *ReadPortableIDs(void) {
    NSData *data = [[NSFileHandle fileHandleWithStandardInput] readDataToEndOfFile];
    if (!data.length) {
        return @[];
    }
    NSString *text = [[NSString alloc] initWithData:data encoding:NSUTF8StringEncoding] ?: @"";
    NSMutableArray<NSString *> *ids = [NSMutableArray array];
    for (NSString *line in [text componentsSeparatedByCharactersInSet:
                            [NSCharacterSet newlineCharacterSet]]) {
        NSString *trimmed = [line stringByTrimmingCharactersInSet:
                             [NSCharacterSet whitespaceAndNewlineCharacterSet]];
        if (trimmed.length > 0 && ![ids containsObject:trimmed]) {
            [ids addObject:trimmed];
        }
    }
    return ids;
}

static NSDictionary<NSString *, NSDictionary *> *AnalysisState(
    NSString *databasePath,
    NSArray<NSString *> *portableIDs
) {
    sqlite3 *db = NULL;
    if (sqlite3_open_v2(databasePath.UTF8String, &db, SQLITE_OPEN_READONLY, NULL)) {
        if (db) sqlite3_close(db);
        return @{};
    }
    sqlite3_busy_timeout(db, 1000);
    NSMutableDictionary<NSString *, NSDictionary *> *result = [NSMutableDictionary dictionary];
    const char *sql =
        "SELECT bpm, analysis_flags, is_missing FROM asset "
        "WHERE location_id = 2 AND portable_id = ? LIMIT 1";
    sqlite3_stmt *stmt = NULL;
    if (sqlite3_prepare_v2(db, sql, -1, &stmt, NULL) == SQLITE_OK) {
        for (NSString *portableID in portableIDs) {
            sqlite3_reset(stmt);
            sqlite3_clear_bindings(stmt);
            sqlite3_bind_text(stmt, 1, portableID.UTF8String, -1, SQLITE_TRANSIENT);
            if (sqlite3_step(stmt) == SQLITE_ROW) {
                double bpm = sqlite3_column_type(stmt, 0) == SQLITE_NULL
                    ? 0.0 : sqlite3_column_double(stmt, 0);
                int flags = sqlite3_column_int(stmt, 1);
                int missing = sqlite3_column_int(stmt, 2);
                result[portableID] = @{
                    @"bpm": @(bpm),
                    @"analysis_flags": @(flags),
                    @"is_missing": @(missing),
                };
            }
        }
    }
    if (stmt) sqlite3_finalize(stmt);
    sqlite3_close(db);
    return result;
}

static BOOL QuickCheck(NSString *databasePath) {
    sqlite3 *db = NULL;
    if (sqlite3_open_v2(databasePath.UTF8String, &db, SQLITE_OPEN_READONLY, NULL)) {
        if (db) sqlite3_close(db);
        return NO;
    }
    sqlite3_busy_timeout(db, 1000);
    sqlite3_stmt *stmt = NULL;
    BOOL ok = NO;
    if (sqlite3_prepare_v2(db, "PRAGMA quick_check", -1, &stmt, NULL) == SQLITE_OK
        && sqlite3_step(stmt) == SQLITE_ROW) {
        const unsigned char *text = sqlite3_column_text(stmt, 0);
        ok = text && [@"ok" isEqualToString:[NSString stringWithUTF8String:(const char *)text]];
    }
    if (stmt) sqlite3_finalize(stmt);
    sqlite3_close(db);
    return ok;
}

static BOOL AnalysisRowReady(NSDictionary *row) {
    if (!row || [row[@"is_missing"] intValue] != 0) {
        return NO;
    }
    // Hot-imported MP3s can finish at flags 24 (0x18) instead of 31.
    return ([row[@"analysis_flags"] intValue] & 24) == 24;
}

static void TerminatePID(pid_t pid) {
    if (pid > 0 && ProcessAlive(pid)) {
        kill(pid, SIGTERM);
    }
}

int main(void) {
    @autoreleasepool {
        NSArray<NSString *> *portableIDs = ReadPortableIDs();
        if (portableIDs.count == 0) {
            EmitJSON(@{@"ok": @NO, @"reason": @"no_targets"});
            return 0;
        }
        if (![SeratoUIAutomation hasAccessibilityPermission]) {
            EmitJSON(@{@"ok": @NO, @"reason": @"needs_accessibility"});
            return 0;
        }
        if (![SeratoUIAutomation hasScreenCapturePermission]) {
            EmitJSON(@{@"ok": @NO, @"reason": @"needs_screen_recording"});
            return 0;
        }
        if (SeratoApp()) {
            EmitJSON(@{@"ok": @NO, @"reason": @"serato_running"});
            return 0;
        }

        NSRunningApplication *previousFrontmost =
            [NSWorkspace sharedWorkspace].frontmostApplication;
        NSString *launchError = nil;
        NSTask *openTask = [[NSTask alloc] init];
        openTask.executableURL = [NSURL fileURLWithPath:@"/usr/bin/open"];
        openTask.arguments = @[@"-g", @"-a", @"Serato DJ Pro"];
        openTask.standardOutput = [NSPipe pipe];
        openTask.standardError = [NSPipe pipe];
        @try {
            NSError *taskError = nil;
            if (![openTask launchAndReturnError:&taskError]) {
                launchError = taskError.localizedDescription ?: @"无法启动 Serato";
            } else {
                [openTask waitUntilExit];
            }
        } @catch (NSException *exception) {
            launchError = exception.reason ?: @"无法启动 Serato";
        }
        if (!launchError && openTask.terminationStatus != 0) {
            launchError = @"Serato 启动命令失败";
        }
        if (launchError) {
            EmitJSON(@{@"ok": @NO, @"reason": @"serato_launch_failed",
                       @"error": launchError});
            return 0;
        }

        NSRunningApplication *launched = nil;
        NSTimeInterval launchDeadline = [NSDate timeIntervalSinceReferenceDate] + 12.0;
        while ([NSDate timeIntervalSinceReferenceDate] < launchDeadline) {
            launched = SeratoApp();
            if (launched) break;
            usleep(250000);
        }
        if (!launched) {
            EmitJSON(@{@"ok": @NO, @"reason": @"serato_launch_failed",
                       @"error": @"未能检测到 Serato 进程"});
            return 0;
        }
        pid_t launchedPID = launched.processIdentifier;

        NSString *uiError = nil;
        if (![SeratoUIAutomation ensureSeratoReadyWithTimeout:35.0 error:&uiError]) {
            TerminatePID(launchedPID);
            EmitJSON(@{@"ok": @NO, @"reason": @"serato_ui_failed",
                       @"error": uiError ?: @"Serato 界面未就绪"});
            return 0;
        }

        if (![SeratoUIAutomation selectCrateNamed:@"新歌存放"
                                      parentName:nil
                                  parentExpanded:YES
                                           error:&uiError]) {
            TerminatePID(launchedPID);
            EmitJSON(@{@"ok": @NO, @"reason": @"crate_select_failed",
                       @"error": uiError ?: @"无法选择新歌存放 Crate"});
            return 0;
        }
        usleep(350000);
        if (![SeratoUIAutomation clickAnalyzeFilesWithError:&uiError]) {
            TerminatePID(launchedPID);
            EmitJSON(@{@"ok": @NO, @"reason": @"analyze_click_failed",
                       @"error": uiError ?: @"无法点击分析文件按钮"});
            return 0;
        }

        // Restore the previously active app immediately after the two clicks.
        BOOL canDetectTakeover = NO;
        if (previousFrontmost
            && !previousFrontmost.isTerminated
            && ![(previousFrontmost.bundleIdentifier ?: @"") isEqualToString:kSeratoBundleID]) {
            [previousFrontmost activateWithOptions:NSApplicationActivateAllWindows];
            usleep(450000);
            NSString *frontID =
                [NSWorkspace sharedWorkspace].frontmostApplication.bundleIdentifier ?: @"";
            canDetectTakeover = ![frontID isEqualToString:kSeratoBundleID];
        }
        if (!canDetectTakeover) {
            NSRunningApplication *finder =
                [NSRunningApplication runningApplicationsWithBundleIdentifier:@"com.apple.finder"]
                    .firstObject;
            if (finder) {
                [finder activateWithOptions:NSApplicationActivateAllWindows];
                usleep(450000);
                NSString *frontID =
                    [NSWorkspace sharedWorkspace].frontmostApplication.bundleIdentifier ?: @"";
                canDetectTakeover = ![frontID isEqualToString:kSeratoBundleID];
            }
        }
        NSTimeInterval restoredAt = [NSDate timeIntervalSinceReferenceDate];

        NSString *databasePath = V2SeratoLibraryDatabasePath();
        NSTimeInterval deadline = [NSDate timeIntervalSinceReferenceDate] + 180.0;
        BOOL allAnalyzed = NO;
        BOOL userTookOver = NO;
        NSRunningApplication *current = launched;
        NSMutableArray<NSString *> *stillAnalyzing = [NSMutableArray array];

        while ([NSDate timeIntervalSinceReferenceDate] < deadline) {
            current = SeratoApp();
            if (!current || current.isTerminated) {
                EmitJSON(@{@"ok": @NO, @"reason": @"serato_exited"});
                return 0;
            }
            if (canDetectTakeover
                && [NSDate timeIntervalSinceReferenceDate] - restoredAt > 1.0
                && current.isActive) {
                userTookOver = YES;
                break;
            }

            NSDictionary<NSString *, NSDictionary *> *state =
                AnalysisState(databasePath, portableIDs);
            [stillAnalyzing removeAllObjects];
            for (NSString *portableID in portableIDs) {
                NSDictionary *row = state[portableID];
                if (!AnalysisRowReady(row)) {
                    [stillAnalyzing addObject:portableID];
                }
            }
            if (stillAnalyzing.count == 0) {
                allAnalyzed = YES;
                break;
            }
            usleep(300000);
        }

        if (userTookOver) {
            EmitJSON(@{@"ok": @YES, @"reason": @"user_took_over",
                       @"pid": @(launchedPID)});
            return 0;
        }
        if (!allAnalyzed) {
            TerminatePID(launchedPID);
            usleep(1200000);
            EmitJSON(@{@"ok": @NO, @"reason": @"timeout",
                       @"incomplete": stillAnalyzing,
                       @"error": @"等待 Serato 完成自带分析超时"});
            return 0;
        }

        // Let Serato commit the final analysis rows, then stop the instance
        // that this helper launched. Never stop an already-running user session.
        usleep(1000000);
        TerminatePID(launchedPID);
        NSTimeInterval exitDeadline = [NSDate timeIntervalSinceReferenceDate] + 12.0;
        while (ProcessAlive(launchedPID)
               && [NSDate timeIntervalSinceReferenceDate] < exitDeadline) {
            usleep(200000);
        }
        if (ProcessAlive(launchedPID)) {
            EmitJSON(@{@"ok": @NO, @"reason": @"serato_exit_failed",
                       @"pid": @(launchedPID),
                       @"error": @"后台 Serato 未能自动退出"});
            return 0;
        }
        if (!QuickCheck(databasePath)) {
            EmitJSON(@{@"ok": @NO, @"reason": @"database_check_failed",
                       @"error": @"Serato 曲库完整性检查失败"});
            return 0;
        }

        EmitJSON(@{
            @"ok": @YES,
            @"pid": @(launchedPID),
            @"analyzed_count": @(portableIDs.count),
            @"serato_closed": @YES,
        });
    }
    return 0;
}
