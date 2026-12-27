#import <Cocoa/Cocoa.h>
#import <AVFoundation/AVFoundation.h>
#import <signal.h>
#import <time.h>

static NSString * const kProjectDir = @"/Users/a1234/Music/ncm-auto";
static NSString * const kWatcherPath = @"/Users/a1234/Music/ncm-auto/watcher.py";
static NSString * const kNetEaseDir = @"/Users/a1234/Music/网易云音乐";
static NSString * const kProcessedDir = @"/Users/a1234/Music/网易云音乐/已处理";
static NSString * const kRadioDir = @"/Users/a1234/Music/网易云音乐/电台节目";
static NSString * const kOutputDir = @"/Users/a1234/Music/PioneerDJ/新歌存放";
static NSString * const kStateDir = @"/Users/a1234/Music/ncm-auto/state";
static NSString * const kProcessedJSON = @"/Users/a1234/Music/ncm-auto/state/processed.json";
static NSString * const kRuntimeJSON = @"/Users/a1234/Music/ncm-auto/state/runtime.json";
static NSString * const kPendingJSON = @"/Users/a1234/Music/ncm-auto/state/pending_serato.json";

@interface AppDelegate : NSObject <NSApplicationDelegate, NSTableViewDataSource, NSTableViewDelegate>
@property(nonatomic, strong) NSWindow *window;
@property(nonatomic, strong) NSButton *startButton;
@property(nonatomic, strong) NSButton *stopButton;
@property(nonatomic, strong) NSTextField *statusLabel;
@property(nonatomic, strong) NSTextField *detailLabel;
@property(nonatomic, strong) NSTableView *tableView;
@property(nonatomic, strong) NSScrollView *tableScroll;
@property(nonatomic, strong) NSMutableArray<NSDictionary *> *tracks;
@property(nonatomic, strong) NSMutableDictionary<NSString *, NSImage *> *coverCache;
@property(nonatomic, strong) NSTimer *refreshTimer;
@property(nonatomic, strong) NSTask *watcherTask;
@property(nonatomic, copy) NSString *resolvedPythonPath;
@end

@implementation AppDelegate

- (void)applicationDidFinishLaunching:(NSNotification *)notification {
    self.tracks = [NSMutableArray array];
    self.coverCache = [NSMutableDictionary dictionary];
    [self buildWindow];
    [self refreshUI];
    self.refreshTimer = [NSTimer scheduledTimerWithTimeInterval:1.5
                                                         target:self
                                                       selector:@selector(refreshUI)
                                                       userInfo:nil
                                                        repeats:YES];
}

- (BOOL)applicationShouldTerminateAfterLastWindowClosed:(NSApplication *)sender {
    return YES;
}

- (void)applicationWillTerminate:(NSNotification *)notification {
    [self.refreshTimer invalidate];
    [self stop:nil];
}

- (void)buildWindow {
    NSScreen *screen = [NSScreen mainScreen];
    CGFloat screenWidth = screen.frame.size.width;
    CGFloat screenHeight = screen.frame.size.height;
    CGFloat width = MAX(480.0, screenWidth * 0.34);
    CGFloat height = MAX(420.0, screenHeight * 0.48);
    NSRect frame = NSMakeRect(0, 0, width, height);
    self.window = [[NSWindow alloc] initWithContentRect:frame
                                              styleMask:NSWindowStyleMaskTitled
                                                          | NSWindowStyleMaskClosable
                                                          | NSWindowStyleMaskMiniaturizable
                                                backing:NSBackingStoreBuffered
                                                  defer:NO];
    self.window.title = @"DJ_Lilmar音频转换王V1.2.1";
    self.window.minSize = NSMakeSize(width, height);
    [self.window center];

    NSView *content = [[NSView alloc] initWithFrame:frame];
    self.window.contentView = content;

    self.statusLabel = [self labelWithFrame:NSMakeRect(16, frame.size.height - 44, width - 32, 24)
                                      text:@"已停止"
                                      size:16
                                      bold:YES];
    self.detailLabel = [self labelWithFrame:NSMakeRect(16, frame.size.height - 66, width - 32, 18)
                                      text:@""
                                      size:12
                                      bold:NO];
    [content addSubview:self.statusLabel];
    [content addSubview:self.detailLabel];

    NSArray<NSArray<NSString *> *> *buttons = @[
        @[@"开启监听", @"start:"],
        @[@"停止监听", @"stop:"],
        @[@"导入到 Serato", @"importToSerato:"],
        @[@"一键整理BPM", @"fixBpm:"],
        @[@"归类到Crate", @"organizeCrates:"],
        @[@"打开输出目录", @"openOutput:"],
        @[@"清空转换记录", @"clearHistory:"],
        @[@"清理旧音乐", @"cleanOld:"],
        @[@"使用说明", @"showHelp:"],
    ];
    CGFloat buttonWidth = 112;
    CGFloat buttonHeight = 34;
    CGFloat buttonGap = 8;
    CGFloat buttonX = 8;
    CGFloat buttonTop = frame.size.height - 96;
    for (NSArray<NSString *> *item in buttons) {
        NSString *action = item[1];
        NSInteger row = 0;
        NSInteger column = 0;
        if ([action isEqualToString:@"start:"]) {
            row = 0;
            column = 0;
        } else if ([action isEqualToString:@"stop:"]) {
            row = 0;
            column = 1;
        } else if ([action isEqualToString:@"importToSerato:"]) {
            row = 1;
            column = 0;
        } else if ([action isEqualToString:@"fixBpm:"]) {
            row = 1;
            column = 1;
        } else if ([action isEqualToString:@"organizeCrates:"]) {
            row = 1;
            column = 2;
        } else {
            row = 2;
            NSArray<NSString *> *otherActions = @[
                @"openOutput:",
                @"clearHistory:",
                @"cleanOld:",
                @"showHelp:",
            ];
            column = [otherActions indexOfObject:action];
        }
        CGFloat x = buttonX + column * (buttonWidth + buttonGap);
        CGFloat y = buttonTop - row * (buttonHeight + buttonGap);
        NSButton *button = [NSButton buttonWithTitle:item[0] target:self action:NSSelectorFromString(item[1])];
        button.frame = NSMakeRect(x, y, buttonWidth, buttonHeight);
        button.bezelStyle = NSBezelStyleRounded;
        button.font = [NSFont systemFontOfSize:12 weight:NSFontWeightRegular];
        [content addSubview:button];
        if ([item[1] isEqualToString:@"start:"]) self.startButton = button;
        if ([item[1] isEqualToString:@"stop:"]) self.stopButton = button;
    }

    NSRect tableFrame = NSMakeRect(16, 12, width - 32, 170);

    self.tableScroll = [[NSScrollView alloc] initWithFrame:tableFrame];
    self.tableScroll.hasVerticalScroller = YES;
    self.tableScroll.autohidesScrollers = YES;

    self.tableView = [[NSTableView alloc] initWithFrame:self.tableScroll.bounds];
    [self addColumn:@"track" title:@"歌曲" width:width - 32];
    self.tableView.dataSource = self;
    self.tableView.delegate = self;
    self.tableView.usesAlternatingRowBackgroundColors = YES;
    self.tableView.rowHeight = 48;
    self.tableScroll.documentView = self.tableView;
    [content addSubview:self.tableScroll];

    [self.window makeKeyAndOrderFront:nil];
}

- (void)addColumn:(NSString *)identifier title:(NSString *)title width:(CGFloat)width {
    NSTableColumn *column = [[NSTableColumn alloc] initWithIdentifier:identifier];
    column.title = title;
    column.width = width;
    [self.tableView addTableColumn:column];
}

- (NSTextField *)labelWithFrame:(NSRect)frame text:(NSString *)text size:(CGFloat)size bold:(BOOL)bold {
    NSTextField *label = [[NSTextField alloc] initWithFrame:frame];
    label.editable = NO;
    label.selectable = NO;
    label.bordered = NO;
    label.drawsBackground = NO;
    label.stringValue = text ?: @"";
    label.font = [NSFont systemFontOfSize:size weight:bold ? NSFontWeightSemibold : NSFontWeightRegular];
    return label;
}

- (void)refreshUI {
    BOOL running = [self isWatcherRunning];
    self.statusLabel.stringValue = running ? @"已打开监听" : @"已停止";
    self.statusLabel.textColor = running ? [NSColor systemGreenColor] : [NSColor systemRedColor];

    NSArray<NSDictionary *> *tracks = [self loadTracks];
    self.tracks = [tracks mutableCopy];
    self.detailLabel.stringValue = [NSString stringWithFormat:@"已转换 %lu 首 | 待同步 %ld 首",
                                     (unsigned long)self.tracks.count,
                                     (long)[self pendingCount]];
    [self.tableView reloadData];

    self.startButton.enabled = !running;
    self.stopButton.enabled = running;
}

- (BOOL)isWatcherRunning {
    if (self.watcherTask && self.watcherTask.isRunning) {
        return YES;
    }
    NSDictionary *runtime = [self readJSON:kRuntimeJSON];
    NSNumber *pidNumber = runtime[@"pid"];
    if (!pidNumber) {
        return NO;
    }
    pid_t pid = pidNumber.intValue;
    if (pid > 0 && kill(pid, 0) == 0) {
        return YES;
    }
    [self writeJSON:kRuntimeJSON value:@{@"running": @NO}];
    return NO;
}

- (NSArray<NSString *> *)pythonCandidates {
    NSMutableArray<NSString *> *paths = [NSMutableArray array];
    NSString *bundled = [[[NSBundle mainBundle] resourcePath]
        stringByAppendingPathComponent:@"python/bin/python3"];
    if (bundled.length > 0) {
        [paths addObject:bundled];
    }
    [paths addObjectsFromArray:@[
        @"/opt/homebrew/bin/python3",
        @"/usr/local/bin/python3",
        @"/Library/Frameworks/Python.framework/Versions/Current/bin/python3",
        @"/Library/Developer/CommandLineTools/usr/bin/python3",
        [NSHomeDirectory() stringByAppendingPathComponent:@".pyenv/shims/python3"],
        @"/usr/bin/python3",
    ]];

    NSMutableArray<NSString *> *uniquePaths = [NSMutableArray array];
    NSMutableSet<NSString *> *seen = [NSMutableSet set];
    for (NSString *path in paths) {
        if (![seen containsObject:path]) {
            [seen addObject:path];
            [uniquePaths addObject:path];
        }
    }
    return uniquePaths;
}

- (BOOL)validatePythonAtPath:(NSString *)path output:(NSString **)output {
    if (![[NSFileManager defaultManager] isExecutableFileAtPath:path]) {
        if (output) *output = @"文件不存在或不可执行";
        return NO;
    }

    NSTask *probe = [[NSTask alloc] init];
    probe.launchPath = path;
    probe.arguments = @[@"-c", @"import sys; print(sys.version.split()[0])"];
    NSPipe *pipe = [NSPipe pipe];
    probe.standardOutput = pipe;
    probe.standardError = pipe;

    @try {
        [probe launch];
        [probe waitUntilExit];
    } @catch (NSException *exception) {
        if (output) *output = exception.reason ?: @"无法启动";
        return NO;
    }

    NSData *data = [[pipe fileHandleForReading] readDataToEndOfFile];
    NSString *text = [[NSString alloc] initWithData:data encoding:NSUTF8StringEncoding] ?: @"";
    if (output) *output = [text stringByTrimmingCharactersInSet:
        [NSCharacterSet whitespaceAndNewlineCharacterSet]];
    return probe.terminationStatus == 0;
}

- (NSString *)pythonPathOrFailure:(NSString **)failure {
    if (self.resolvedPythonPath) {
        NSString *probeOutput = nil;
        if ([self validatePythonAtPath:self.resolvedPythonPath output:&probeOutput]) {
            return self.resolvedPythonPath;
        }
        self.resolvedPythonPath = nil;
    }

    NSMutableArray<NSString *> *details = [NSMutableArray array];
    for (NSString *path in [self pythonCandidates]) {
        NSString *probeOutput = nil;
        if ([self validatePythonAtPath:path output:&probeOutput]) {
            self.resolvedPythonPath = path;
            return path;
        }
        NSString *line = [NSString stringWithFormat:@"%@：%@",
                          path,
                          probeOutput.length > 0 ? probeOutput : @"不可用"];
        [details addObject:line];
    }

    if (failure) {
        *failure = [NSString stringWithFormat:
            @"没有找到可用的 Python 3。\n\n%@\n\n"
            @"请运行“xcode-select --install”完成安装后重启本 App。",
            [details componentsJoinedByString:@"\n"]];
    }
    return nil;
}

- (NSMutableDictionary<NSString *, NSString *> *)pythonEnvironment {
    NSMutableDictionary<NSString *, NSString *> *environment =
        [[[NSProcessInfo processInfo] environment] mutableCopy];
    environment[@"PYTHONUNBUFFERED"] = @"1";
    environment[@"PATH"] = @"/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin";
    return environment;
}

- (NSFileHandle *)watcherLogHandle {
    NSString *logDir = [kProjectDir stringByAppendingPathComponent:@"logs"];
    NSString *logPath = [logDir stringByAppendingPathComponent:@"watcher-launch.log"];
    [[NSFileManager defaultManager] createDirectoryAtPath:logDir
                              withIntermediateDirectories:YES
                                               attributes:nil
                                                    error:nil];
    if (![[NSFileManager defaultManager] fileExistsAtPath:logPath]) {
        [[NSFileManager defaultManager] createFileAtPath:logPath contents:nil attributes:nil];
    }
    NSFileHandle *handle = [NSFileHandle fileHandleForWritingAtPath:logPath];
    [handle seekToEndOfFile];
    return handle;
}

- (NSInteger)runPythonScript:(NSString *)script
                   arguments:(NSArray<NSString *> *)arguments
                      output:(NSString **)output
                       error:(NSString **)error {
    NSString *failure = nil;
    NSString *pythonPath = [self pythonPathOrFailure:&failure];
    if (!pythonPath) {
        if (error) *error = failure;
        return -1;
    }

    NSTask *task = [[NSTask alloc] init];
    task.launchPath = pythonPath;
    task.arguments = [@[@"-B", script] arrayByAddingObjectsFromArray:arguments ?: @[]];
    task.currentDirectoryPath = kProjectDir;
    task.environment = [self pythonEnvironment];
    NSPipe *pipe = [NSPipe pipe];
    task.standardOutput = pipe;
    task.standardError = pipe;

    @try {
        [task launch];
        [task waitUntilExit];
    } @catch (NSException *exception) {
        if (error) *error = exception.reason ?: @"Python 进程启动失败";
        return -1;
    }

    NSData *data = [[pipe fileHandleForReading] readDataToEndOfFile];
    if (output) {
        *output = [[NSString alloc] initWithData:data encoding:NSUTF8StringEncoding] ?: @"";
    }
    return task.terminationStatus;
}

- (void)start:(id)sender {
    if ([self isWatcherRunning]) {
        [self showAlert:@"监听已经在运行" informative:@""];
        return;
    }

    NSString *failure = nil;
    NSString *pythonPath = [self pythonPathOrFailure:&failure];
    if (!pythonPath) {
        [self showAlert:@"无法开启监听" informative:failure];
        return;
    }

    NSTask *task = [[NSTask alloc] init];
    task.launchPath = pythonPath;
    task.arguments = @[@"-B", kWatcherPath];
    task.currentDirectoryPath = kProjectDir;
    task.environment = [self pythonEnvironment];
    task.standardOutput = [self watcherLogHandle];
    task.standardError = task.standardOutput;
    @try {
        [task launch];
    } @catch (NSException *exception) {
        [self writeJSON:kRuntimeJSON value:@{@"running": @NO}];
        [self showAlert:@"无法开启监听"
           informative:(exception.reason ?: @"监听进程启动失败")];
        return;
    }
    self.watcherTask = task;

    __weak AppDelegate *weakSelf = self;
    task.terminationHandler = ^(NSTask *finishedTask) {
        dispatch_async(dispatch_get_main_queue(), ^{
            AppDelegate *strongSelf = weakSelf;
            if (!strongSelf) return;
            if (strongSelf.watcherTask == finishedTask) {
                strongSelf.watcherTask = nil;
            }
            [strongSelf writeJSON:kRuntimeJSON value:@{
                @"running": @NO,
                @"exit_status": @(finishedTask.terminationStatus),
            }];
            [strongSelf refreshUI];
        });
    };

    NSDictionary *runtime = @{
        @"running": @YES,
        @"pid": @(task.processIdentifier),
        @"started_at": @(time(NULL)),
    };
    [self writeJSON:kRuntimeJSON value:runtime];
    [self refreshUI];
}

- (void)stop:(id)sender {
    NSDictionary *runtime = [self readJSON:kRuntimeJSON];
    pid_t pid = [runtime[@"pid"] intValue];

    if (self.watcherTask && self.watcherTask.isRunning) {
        [self.watcherTask terminate];
        self.watcherTask = nil;
    } else if (pid > 0 && kill(pid, 0) == 0) {
        kill(pid, SIGTERM);
    }

    [self writeJSON:kRuntimeJSON value:@{@"running": @NO}];
    [self refreshUI];
}

- (void)runOnce:(id)sender {
    if ([self isWatcherRunning]) {
        [self showAlert:@"请先停止监听" informative:@"正在监听时不能单次处理"];
        return;
    }

    NSString *output = nil;
    NSString *failure = nil;
    NSInteger status = [self runPythonScript:kWatcherPath
                                   arguments:@[@"--once"]
                                      output:&output
                                       error:&failure];
    if (status < 0) {
        [self showAlert:@"无法运行单次处理" informative:failure];
        return;
    }
    [self showAlert:(status == 0 ? @"单次处理完成" : @"单次处理失败")
       informative:output ?: @""];
    [self refreshUI];
}

- (void)openOutput:(id)sender {
    [[NSFileManager defaultManager] createDirectoryAtPath:kOutputDir
                              withIntermediateDirectories:YES
                                               attributes:nil
                                                    error:nil];
    [[NSWorkspace sharedWorkspace] openURL:[NSURL fileURLWithPath:kOutputDir]];
}

- (void)importToSerato:(id)sender {
    NSString *output = nil;
    NSString *failure = nil;
    NSInteger status = [self runPythonScript:
        @"/Users/a1234/Music/ncm-auto/direct_import.py"
                                   arguments:@[]
                                      output:&output
                                       error:&failure];
    if (status < 0) {
        [self showAlert:@"无法导入到 Serato" informative:failure];
        return;
    }
    [self showAlert:(status == 0 ? @"导入完成" : @"导入未完成")
       informative:output ?: @""];
    [self refreshUI];
}

- (void)fixBpm:(id)sender {
    NSString *output = nil;
    NSString *failure = nil;
    NSInteger status = [self runPythonScript:
        @"/Users/a1234/Music/ncm-auto/fix_bpm.py"
                                   arguments:@[]
                                      output:&output
                                       error:&failure];
    if (status < 0) {
        [self showAlert:@"无法整理 BPM" informative:failure];
        return;
    }
    [self showAlert:(status == 0 ? @"BPM 整理完成" : @"BPM 整理未完成")
       informative:output ?: @""];
    [self refreshUI];
}

- (void)organizeCrates:(id)sender {
    NSString *output = nil;
    NSString *failure = nil;
    NSInteger status = [self runPythonScript:
        @"/Users/a1234/Music/ncm-auto/organize_crates.py"
                                   arguments:@[]
                                      output:&output
                                       error:&failure];
    if (status < 0) {
        [self showAlert:@"无法归类到 Crate" informative:failure];
        return;
    }
    [self showAlert:(status == 0 ? @"Crate 归类完成" : @"Crate 归类未完成")
       informative:output ?: @""];
    [self refreshUI];
}

- (void)clearHistory:(id)sender {
    NSAlert *alert = [[NSAlert alloc] init];
    alert.messageText = @"确定清空已转换歌曲记录吗？";
    alert.informativeText = @"只会清空 processed.json，不会删除已生成的 MP3。";
    [alert addButtonWithTitle:@"清空"];
    [alert addButtonWithTitle:@"取消"];
    if ([alert runModal] != NSAlertFirstButtonReturn) {
        return;
    }
    [self writeJSON:kProcessedJSON value:@{}];
    [self refreshUI];
}

- (void)cleanOld:(id)sender {
    NSAlert *alert = [[NSAlert alloc] init];
    alert.messageText = @"确定清理旧 NCM 和 LRC 文件吗？";
    alert.informativeText = @"会删除网易云音乐目录及“已处理”目录中的 .ncm 和 .lrc，此操作不可恢复。";
    [alert addButtonWithTitle:@"清理"];
    [alert addButtonWithTitle:@"取消"];
    if ([alert runModal] != NSAlertFirstButtonReturn) {
        return;
    }

    NSInteger count = [self deleteFilesWithExtensions:@[@"ncm", @"lrc"] inDirectory:kNetEaseDir];
    count += [self deleteFilesWithExtensions:@[@"ncm", @"lrc"] inDirectory:kRadioDir];
    count += [self deleteFilesWithExtensions:@[@"ncm", @"lrc"] inDirectory:kProcessedDir];
    [self showAlert:[NSString stringWithFormat:@"已清理 %ld 个文件", (long)count] informative:@""];
    [self refreshUI];
}

- (void)showHelp:(id)sender {
    NSString *instructions = @"使用说明\n\n"
    "1. 在网易云音乐中下载歌曲，文件会进入 /Users/a1234/Music/网易云音乐。\n"
    "2. 打开本 App，点击“开启监听”。\n"
    "3. 程序会自动转换 NCM/MP3/FLAC 到 /Users/a1234/Music/PioneerDJ/新歌存放。\n"
    "4. Serato 关闭时，会自动导入到“新歌存放”crate。\n"
    "5. Serato 打开时，点击“导入到 Serato”手动热导入。\n"
    "6. “清空转换记录”只清历史，不删除 MP3。\n"
    "7. “清理旧音乐”会删除网易云目录及已处理目录中的 NCM/LRC。\n\n"
    "8. “一键整理BPM”和“归类到Crate”只处理升级后新导入 Serato 的歌曲，"
    "并且只针对“新歌存放”crate；之前已经整理或归类的旧歌不会重复处理。\n"
    "9. 歌手为 KenRobb、macoversea、uzzy、lilasian 时，归类会放入 hiphop中文。\n\n"
    "版本记录\n"
    "V1.0：首个原生版本，支持监听、转换、导入、清空记录、清理旧文件。\n"
    "V1.1：移除日志显示，调整按钮与窗口，修复 Serato 运行状态判断，自动导入逻辑。\n"
    "V1.2：增加使用说明；转换记录改为封面 + 歌曲名 + 歌手；优化按钮三排布局与滚动浏览；增加 Serato 关闭时一键整理低于 90 BPM 的新歌和按中英文/BPM 归类 Crate。\n"
    "V1.2 更新：BPM 整理和 Crate 归类只处理新导入歌曲，并增加 KenRobb、macoversea、uzzy、lilasian 的 hiphop中文归类规则。\n"
    "V1.2.1：修复 macOS 更新后系统 Python 路径失效，导致开启监听后立即停止的问题；增加可用运行时探测与启动错误提示。";

    NSAlert *alert = [[NSAlert alloc] init];
    alert.messageText = @"DJ_Lilmar音频转换王V1.2.1 使用说明";
    alert.informativeText = instructions;
    [alert addButtonWithTitle:@"关闭"];
    [alert runModal];
}

- (NSArray<NSDictionary *> *)loadTracks {
    NSDictionary *manifest = [self readJSON:kProcessedJSON];
    if (![manifest isKindOfClass:[NSDictionary class]]) {
        return @[];
    }
    NSMutableArray<NSDictionary *> *tracks = [NSMutableArray array];
    for (NSString *hash in manifest) {
        id item = manifest[hash];
        if (![item isKindOfClass:[NSDictionary class]]) {
            continue;
        }
        NSString *source = item[@"source"] ?: @"";
        NSString *output = item[@"output"] ?: @"";
        NSNumber *created = item[@"created"] ?: @0;
        NSString *fileName = [output lastPathComponent];
        NSString *stem = [fileName stringByDeletingPathExtension];
        NSString *title = stem;
        NSString *artist = @"";
        NSRange separator = [stem rangeOfString:@" - "];
        if (separator.location != NSNotFound) {
            title = [stem substringToIndex:separator.location];
            artist = [stem substringFromIndex:NSMaxRange(separator)];
        }
        NSMutableDictionary *track = [@{
            @"file_name": fileName,
            @"source": source,
            @"output": output,
            @"created": created,
            @"title": title,
            @"artist": artist,
        } mutableCopy];
        [tracks addObject:track];
    }
    [tracks sortUsingComparator:^NSComparisonResult(NSDictionary *a, NSDictionary *b) {
        return [b[@"created"] compare:a[@"created"]];
    }];
    return tracks;
}

- (NSInteger)pendingCount {
    NSString *path = [kStateDir stringByAppendingPathComponent:@"pending_serato.json"];
    NSData *data = [NSData dataWithContentsOfFile:path];
    if (!data) {
        return 0;
    }
    id value = [NSJSONSerialization JSONObjectWithData:data options:0 error:nil];
    return [value isKindOfClass:[NSArray class]] ? [value count] : 0;
}

- (NSInteger)deleteFilesWithExtensions:(NSArray<NSString *> *)extensions inDirectory:(NSString *)directory {
    NSFileManager *fm = [NSFileManager defaultManager];
    NSArray<NSString *> *files = [fm contentsOfDirectoryAtPath:directory error:nil] ?: @[];
    NSInteger count = 0;
    for (NSString *file in files) {
        NSString *ext = [file pathExtension].lowercaseString;
        if ([extensions containsObject:ext]) {
            NSString *path = [directory stringByAppendingPathComponent:file];
            if ([fm removeItemAtPath:path error:nil]) {
                count++;
            }
        }
    }
    return count;
}

- (NSDictionary *)readJSON:(NSString *)path {
    NSData *data = [NSData dataWithContentsOfFile:path];
    if (!data) {
        return @{};
    }
    id value = [NSJSONSerialization JSONObjectWithData:data options:0 error:nil];
    return [value isKindOfClass:[NSDictionary class]] ? value : @{};
}

- (void)writeJSON:(NSString *)path value:(id)value {
    [[NSFileManager defaultManager] createDirectoryAtPath:kStateDir
                              withIntermediateDirectories:YES
                                               attributes:nil
                                                    error:nil];
    NSData *data = [NSJSONSerialization dataWithJSONObject:value options:NSJSONWritingPrettyPrinted error:nil];
    [data writeToFile:path atomically:YES];
}

- (void)showAlert:(NSString *)message informative:(NSString *)informative {
    NSAlert *alert = [[NSAlert alloc] init];
    alert.messageText = message ?: @"";
    alert.informativeText = informative ?: @"";
    [alert addButtonWithTitle:@"好"];
    [alert runModal];
}

#pragma mark - Table Data Source

- (NSInteger)numberOfRowsInTableView:(NSTableView *)tableView {
    return self.tracks.count;
}

- (NSView *)tableView:(NSTableView *)tableView viewForTableColumn:(NSTableColumn *)tableColumn row:(NSInteger)row {
    NSString *identifier = tableColumn.identifier ?: @"";
    NSDictionary *track = self.tracks[row];
    NSTableCellView *cell = [tableView makeViewWithIdentifier:identifier owner:self];
    if (!cell) {
        cell = [[NSTableCellView alloc] initWithFrame:NSMakeRect(0, 0, tableColumn.width, 48)];
        cell.identifier = identifier;

        NSImageView *imageView = [[NSImageView alloc] initWithFrame:NSMakeRect(4, 4, 44, 40)];
        imageView.imageScaling = NSImageScaleProportionallyUpOrDown;
        imageView.tag = 100;
        [cell addSubview:imageView];

        NSTextField *textField = [[NSTextField alloc] initWithFrame:NSMakeRect(56, 8, tableColumn.width - 60, 32)];
        textField.editable = NO;
        textField.selectable = NO;
        textField.bordered = NO;
        textField.drawsBackground = NO;
        textField.lineBreakMode = NSLineBreakByTruncatingTail;
        textField.font = [NSFont systemFontOfSize:13 weight:NSFontWeightRegular];
        textField.tag = 101;
        [cell addSubview:textField];
    }

    NSImageView *imageView = [cell viewWithTag:100];
    NSTextField *textField = [cell viewWithTag:101];
    imageView.image = [self coverImageForPath:track[@"output"]];
    NSString *title = track[@"title"] ?: @"";
    NSString *artist = track[@"artist"] ?: @"";
    if (artist.length > 0) {
        textField.stringValue = [NSString stringWithFormat:@"%@ - %@", title, artist];
    } else {
        textField.stringValue = title;
    }
    return cell;
}

- (NSImage *)coverImageForPath:(NSString *)path {
    if (!path.length) {
        return [self fallbackCoverImage];
    }
    NSImage *cached = self.coverCache[path];
    if (cached) {
        return cached;
    }

    NSURL *url = [NSURL fileURLWithPath:path];
    AVURLAsset *asset = [AVURLAsset URLAssetWithURL:url options:nil];
    for (AVMetadataItem *item in asset.commonMetadata) {
        if ([item.commonKey isEqualToString:AVMetadataCommonKeyArtwork]) {
            id value = item.value;
            if ([value isKindOfClass:[NSData class]]) {
                NSImage *image = [[NSImage alloc] initWithData:value];
                if (image) {
                    self.coverCache[path] = image;
                    return image;
                }
            }
        }
    }

    NSImage *fallback = [self fallbackCoverImage];
    self.coverCache[path] = fallback;
    return fallback;
}

- (NSImage *)fallbackCoverImage {
    NSImage *image = [NSImage imageWithSystemSymbolName:@"music.note" accessibilityDescription:@"歌曲"];
    if (!image) {
        image = [[NSWorkspace sharedWorkspace] iconForFile:@"/System/Applications/Music.app"];
    }
    return image;
}

@end

int main(int argc, const char *argv[]) {
    @autoreleasepool {
        NSApplication *app = [NSApplication sharedApplication];
        [app setActivationPolicy:NSApplicationActivationPolicyRegular];
        [app activateIgnoringOtherApps:YES];
        AppDelegate *delegate = [[AppDelegate alloc] init];
        app.delegate = delegate;
        [app run];
    }
    return 0;
}
