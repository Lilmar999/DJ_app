#import <Cocoa/Cocoa.h>
#import <ApplicationServices/ApplicationServices.h>
#import <CoreGraphics/CoreGraphics.h>
#import <DiskArbitration/DiskArbitration.h>
#import <QuartzCore/QuartzCore.h>
#import <UniformTypeIdentifiers/UniformTypeIdentifiers.h>
#import <WebKit/WebKit.h>
#import <math.h>
#import <signal.h>
#import <string.h>
#import <time.h>
#import <unistd.h>
#import "SeratoUIAutomation.h"

#ifndef NCM_APP_VERSION
#define NCM_APP_VERSION "3.0.1"
#endif

#ifndef CRATEFLOW_RELEASE_BUILD
#define CRATEFLOW_RELEASE_BUILD 0
#endif

static NSString * const kAppVersion = @NCM_APP_VERSION;
static NSString *AppDisplayName(void) {
    static NSString *name;
    static dispatch_once_t onceToken;
    dispatch_once(&onceToken, ^{
        name = [NSString stringWithFormat:@"CrateFlow V%@", kAppVersion];
    });
    return name;
}
static const CGFloat kExpandedPanelWidth = 342.0;
static const CGFloat kExpandedPanelHeight = 444.0;
static const CGFloat kCompactPanelSize = 72.0;
static const CGFloat kExpandedPanelInset = 18.0;

static NSString *AppConfigDirectory(void) {
    return [[NSHomeDirectory() stringByAppendingPathComponent:@"Library/Application Support"]
        stringByAppendingPathComponent:@"CrateFlow"];
}

static NSString *AppConfigFilePath(void) {
    const char *override = getenv("CRATEFLOW_CONFIG_FILE");
    if (override && strlen(override) > 0) {
        return [NSString stringWithUTF8String:override];
    }
    return [AppConfigDirectory() stringByAppendingPathComponent:@"config.json"];
}

static NSDictionary *AppConfigDictionary(void) {
    NSData *data = [NSData dataWithContentsOfFile:AppConfigFilePath()];
    if (!data) {
        return @{};
    }
    id value = [NSJSONSerialization JSONObjectWithData:data options:0 error:nil];
    return [value isKindOfClass:[NSDictionary class]] ? value : @{};
}

static NSString *ConfiguredString(NSString *key, NSString *fallback) {
    id value = AppConfigDictionary()[key];
    if ([value isKindOfClass:[NSString class]]) {
        NSString *text = [(NSString *)value stringByTrimmingCharactersInSet:
            [NSCharacterSet whitespaceAndNewlineCharacterSet]];
        if (text.length > 0) {
            return text;
        }
    }
    return fallback;
}

static NSString *ConfiguredPath(NSString *key, NSString *fallback) {
    return [ConfiguredString(key, fallback) stringByExpandingTildeInPath];
}

static BOOL ConfiguredBool(NSString *key, BOOL fallback) {
    id value = AppConfigDictionary()[key];
    if ([value isKindOfClass:[NSNumber class]]) {
        return [(NSNumber *)value boolValue];
    }
    return fallback;
}

static NSString *ConfiguredSeratoAppPath(void);
static NSString *ConfiguredNeteaseDownloadDir(void);
static NSString *ConfiguredOutputDir(void);

static BOOL AppConfigurationIsComplete(void) {
    if (![[NSFileManager defaultManager] fileExistsAtPath:AppConfigFilePath()]) {
        return NO;
    }
    NSDictionary *config = AppConfigDictionary();
    for (NSString *key in @[
        @"netease_download_dir",
        @"output_dir",
        @"serato_crate_name",
    ]) {
        id value = config[key];
        if (![value isKindOfClass:[NSString class]]
            || [(NSString *)value stringByTrimmingCharactersInSet:
                [NSCharacterSet whitespaceAndNewlineCharacterSet]].length == 0) {
            return NO;
        }
    }
    NSFileManager *fm = [NSFileManager defaultManager];
    BOOL seratoIsDirectory = NO;
    if (![fm fileExistsAtPath:ConfiguredSeratoAppPath() isDirectory:&seratoIsDirectory]) {
        return NO;
    }
    BOOL neteaseIsDirectory = NO;
    if (![fm fileExistsAtPath:ConfiguredNeteaseDownloadDir() isDirectory:&neteaseIsDirectory]
        || !neteaseIsDirectory) {
        return NO;
    }
    BOOL outputIsDirectory = NO;
    if (![fm fileExistsAtPath:ConfiguredOutputDir() isDirectory:&outputIsDirectory]
        || !outputIsDirectory) {
        return NO;
    }
    return YES;
}

static NSString *DetectSeratoAppPath(void) {
    NSArray<NSString *> *candidates = @[
        @"/Applications/Serato DJ Pro.app",
        [[[NSHomeDirectory() stringByAppendingPathComponent:@"Applications"]
            stringByAppendingPathComponent:@"Serato DJ Pro.app"] copy],
    ];
    for (NSString *path in candidates) {
        if ([[NSFileManager defaultManager] fileExistsAtPath:path]) {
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

static NSString *ConfiguredSeratoAppPath(void) {
    NSString *configured = ConfiguredString(@"serato_app_path", @"");
    if (configured.length > 0) {
        configured = [configured stringByExpandingTildeInPath];
        if ([[NSFileManager defaultManager] fileExistsAtPath:configured]) {
            return configured;
        }
    }
    NSString *detected = DetectSeratoAppPath();
    return detected.length > 0 ? detected : @"/Applications/Serato DJ Pro.app";
}

static NSString *ConfiguredNeteaseDownloadDir(void) {
    return ConfiguredPath(
        @"netease_download_dir",
        [[NSHomeDirectory() stringByAppendingPathComponent:@"Music"]
            stringByAppendingPathComponent:@"网易云音乐"]
    );
}

static NSString *ConfiguredOutputDir(void) {
    return ConfiguredPath(
        @"output_dir",
        [[[NSHomeDirectory() stringByAppendingPathComponent:@"Music"]
            stringByAppendingPathComponent:@"PioneerDJ"]
            stringByAppendingPathComponent:@"新歌存放"]
    );
}

static NSString *ConfiguredCrateName(void) {
    return ConfiguredString(@"serato_crate_name", @"新歌存放");
}

static BOOL ConfiguredDiscoveryEnabled(void) {
    return ConfiguredBool(@"netease_discovery_enabled", NO);
}

static NSString *AppResourceRoot(void) {
    const char *override = getenv("CRATEFLOW_APP_ROOT");
    if (override && strlen(override) > 0) {
        return [[NSString stringWithUTF8String:override] stringByExpandingTildeInPath];
    }
    NSString *bundled = [[[NSBundle mainBundle] resourcePath]
        stringByAppendingPathComponent:@"app"];
    if ([[NSFileManager defaultManager] fileExistsAtPath:
            [bundled stringByAppendingPathComponent:@"watcher.py"]]) {
        return bundled;
    }
    return [[NSHomeDirectory() stringByAppendingPathComponent:@"Music"]
        stringByAppendingPathComponent:@"ncm-auto"];
}

static NSString *UserDataRoot(void) {
    const char *override = getenv("CRATEFLOW_DATA_DIR");
    if (override && strlen(override) > 0) {
        return [[NSString stringWithUTF8String:override] stringByExpandingTildeInPath];
    }
#if CRATEFLOW_RELEASE_BUILD
    return [AppConfigDirectory() stringByAppendingPathComponent:@"data"];
#else
    NSString *legacy = [[NSHomeDirectory() stringByAppendingPathComponent:@"Music"]
        stringByAppendingPathComponent:@"ncm-auto"];
    if ([[NSFileManager defaultManager] fileExistsAtPath:
            [legacy stringByAppendingPathComponent:@"state"]]) {
        return legacy;
    }
    return [AppConfigDirectory() stringByAppendingPathComponent:@"data"];
#endif
}

static NSString *ProjectPath(NSString *relative) {
    NSString *normalized = relative ?: @"";
    BOOL userData = [normalized hasPrefix:@"state/"]
        || [normalized hasPrefix:@"logs/"]
        || [normalized hasPrefix:@"backups/"];
    NSString *root = userData ? UserDataRoot() : AppResourceRoot();
    return [root stringByAppendingPathComponent:normalized];
}

static NSString *MusicPath(NSString *relative) {
    return [[NSHomeDirectory() stringByAppendingPathComponent:@"Music"]
        stringByAppendingPathComponent:relative];
}

static NSString *FormatBytes(long long bytes) {
    static NSByteCountFormatter *formatter;
    static dispatch_once_t onceToken;
    dispatch_once(&onceToken, ^{
        formatter = [[NSByteCountFormatter alloc] init];
        formatter.countStyle = NSByteCountFormatterCountStyleFile;
        formatter.allowedUnits = NSByteCountFormatterUseBytes
            | NSByteCountFormatterUseKB
            | NSByteCountFormatterUseMB
            | NSByteCountFormatterUseGB
            | NSByteCountFormatterUseTB;
        formatter.adaptive = YES;
    });
    return [formatter stringFromByteCount:bytes];
}

static NSString *IntegerText(long long value) {
    static NSNumberFormatter *formatter;
    static dispatch_once_t onceToken;
    dispatch_once(&onceToken, ^{
        formatter = [[NSNumberFormatter alloc] init];
        formatter.numberStyle = NSNumberFormatterDecimalStyle;
        formatter.usesGroupingSeparator = YES;
    });
    return [formatter stringFromNumber:@(value)] ?: [NSString stringWithFormat:@"%lld", value];
}

static NSInteger SafeInteger(id value) {
    if ([value isKindOfClass:[NSNumber class]]
        || [value isKindOfClass:[NSString class]]) {
        return [value integerValue];
    }
    return 0;
}

static double SafeDouble(id value) {
    if ([value isKindOfClass:[NSNumber class]]
        || [value isKindOfClass:[NSString class]]) {
        return [value doubleValue];
    }
    return 0.0;
}

static BOOL SafeBool(id value) {
    if ([value isKindOfClass:[NSNumber class]]
        || [value isKindOfClass:[NSString class]]) {
        return [value boolValue];
    }
    return NO;
}

static NSString *FormatBPMNumber(double bpm) {
    if (bpm <= 0.0) {
        return @"--";
    }
    return fabs(bpm - round(bpm)) < 0.05
        ? [NSString stringWithFormat:@"%.0f", bpm]
        : [NSString stringWithFormat:@"%.1f", bpm];
}

static NSString *FormatBPMLabel(double bpm) {
    NSString *number = FormatBPMNumber(bpm);
    return [number isEqualToString:@"--"]
        ? @"-- BPM"
        : [NSString stringWithFormat:@"%@ BPM", number];
}

static NSString *FormatBPMRange(double minimum, double maximum) {
    if (minimum <= 0.0 || maximum <= minimum) {
        return @"--";
    }
    return [NSString stringWithFormat:@"%@–%@ BPM",
                                      FormatBPMNumber(minimum),
                                      FormatBPMNumber(maximum)];
}

static NSColor *RGBAColor(uint32_t hex, CGFloat alpha) {
    return [NSColor colorWithSRGBRed:((hex >> 16) & 0xFF) / 255.0
                               green:((hex >> 8) & 0xFF) / 255.0
                                blue:(hex & 0xFF) / 255.0
                               alpha:alpha];
}

static NSColor *AppBackgroundColor(void) {
    return RGBAColor(0x0D1218, 1.0);
}

static NSColor *AppPanelColor(void) {
    return RGBAColor(0x181E26, 0.94);
}

static NSColor *AppPanelStrokeColor(void) {
    return RGBAColor(0xFFFFFF, 0.08);
}

static NSColor *AppTextPrimary(void) {
    return RGBAColor(0xF3F6F9, 1.0);
}

static NSColor *AppTextSecondary(void) {
    return RGBAColor(0xABB5BF, 1.0);
}

static NSColor *AppTextMuted(void) {
    return RGBAColor(0x75818C, 1.0);
}

static NSColor *AppAccentCyan(void) {
    return RGBAColor(0x6CC9D8, 1.0);
}

static NSColor *AppAccentGreen(void) {
    return RGBAColor(0x63D3A0, 1.0);
}

static NSColor *AppAccentPink(void) {
    return RGBAColor(0xE57CA6, 1.0);
}

static NSColor *AppAccentAmber(void) {
    return RGBAColor(0xE9B16B, 1.0);
}

static NSColor *AppAccentOrange(void) {
    return RGBAColor(0xF28C58, 1.0);
}

static NSArray<NSColor *> *CalibrationBandColors(void) {
    static NSArray<NSColor *> *colors;
    static dispatch_once_t onceToken;
    dispatch_once(&onceToken, ^{
        colors = @[
            AppAccentCyan(),
            AppAccentGreen(),
            AppAccentAmber(),
            AppAccentOrange(),
            AppAccentPink(),
        ];
    });
    return colors;
}

static NSTimeInterval Uptime(void) {
    return [NSDate timeIntervalSinceReferenceDate];
}

static void RunAlertPreservingFrontmostApplication(NSAlert *alert) {
    NSRunningApplication *previous = NSWorkspace.sharedWorkspace.frontmostApplication;
    if ([previous.bundleIdentifier isEqualToString:NSBundle.mainBundle.bundleIdentifier]) {
        previous = nil;
    }
    [alert runModal];
    if (previous && !previous.terminated) {
        [previous activateWithOptions:0];
    }
}

static NSModalResponse RunAlertPreservingFrontmostApplicationResponse(NSAlert *alert) {
    NSRunningApplication *previous = NSWorkspace.sharedWorkspace.frontmostApplication;
    if ([previous.bundleIdentifier isEqualToString:NSBundle.mainBundle.bundleIdentifier]) {
        previous = nil;
    }
    NSModalResponse response = [alert runModal];
    if (previous && !previous.terminated) {
        [previous activateWithOptions:0];
    }
    return response;
}

static NSColor *CamelotKeyColor(NSInteger number) {
    static NSArray<NSColor *> *colors;
    static dispatch_once_t onceToken;
    dispatch_once(&onceToken, ^{
        colors = @[
            [NSColor colorWithCalibratedRed:0.92 green:0.35 blue:0.47 alpha:1],
            [NSColor colorWithCalibratedRed:0.95 green:0.53 blue:0.27 alpha:1],
            [NSColor colorWithCalibratedRed:0.95 green:0.75 blue:0.25 alpha:1],
            [NSColor colorWithCalibratedRed:0.64 green:0.80 blue:0.30 alpha:1],
            [NSColor colorWithCalibratedRed:0.35 green:0.80 blue:0.46 alpha:1],
            [NSColor colorWithCalibratedRed:0.24 green:0.78 blue:0.66 alpha:1],
            [NSColor colorWithCalibratedRed:0.22 green:0.75 blue:0.84 alpha:1],
            [NSColor colorWithCalibratedRed:0.30 green:0.56 blue:0.98 alpha:1],
            [NSColor colorWithCalibratedRed:0.50 green:0.40 blue:0.98 alpha:1],
            [NSColor colorWithCalibratedRed:0.69 green:0.37 blue:0.98 alpha:1],
            [NSColor colorWithCalibratedRed:0.89 green:0.34 blue:0.86 alpha:1],
            [NSColor colorWithCalibratedRed:0.95 green:0.35 blue:0.61 alpha:1],
        ];
    });
    if (number < 1 || number > (NSInteger)colors.count) {
        return [NSColor systemGrayColor];
    }
    return colors[(NSUInteger)(number - 1)];
}

static NSTextField *MakeLabel(NSString *text,
                              CGFloat size,
                              NSFontWeight weight,
                              NSColor *color) {
    NSTextField *label = [NSTextField labelWithString:text ?: @""];
    label.translatesAutoresizingMaskIntoConstraints = NO;
    label.font = [NSFont systemFontOfSize:size weight:weight];
    label.textColor = color ?: AppTextPrimary();
    label.alignment = NSTextAlignmentLeft;
    label.lineBreakMode = NSLineBreakByTruncatingTail;
    label.maximumNumberOfLines = 1;
    return label;
}

static NSImage *AppIconImage(void) {
    NSImage *image = [NSImage imageNamed:NSImageNameApplicationIcon];
    if (!image) {
        image = [[NSBundle mainBundle] imageForResource:@"AppIcon"];
    }
    if (!image) {
        image = [[NSWorkspace sharedWorkspace]
            iconForFile:[[NSBundle mainBundle] bundlePath]];
    }
    return image;
}

static NSImage *CrateFlowHeadImage(void) {
    static NSImage *image;
    static dispatch_once_t onceToken;
    dispatch_once(&onceToken, ^{
        image = [[NSBundle mainBundle] imageForResource:@"CrateFlowHead"];
        if (!image) {
            image = [[NSImage alloc] initWithContentsOfFile:ProjectPath(@"AppIcon.png")];
        }
        if (!image) {
            image = AppIconImage();
        }
    });
    return image;
}

static NSRect ClampFrameToVisibleFrame(NSRect frame, NSRect visible) {
    if (frame.size.width > visible.size.width) {
        frame.size.width = visible.size.width;
    }
    if (frame.size.height > visible.size.height) {
        frame.size.height = visible.size.height;
    }
    frame.origin.x = MAX(NSMinX(visible),
                         MIN(NSMinX(frame), NSMaxX(visible) - frame.size.width));
    frame.origin.y = MAX(NSMinY(visible),
                         MIN(NSMinY(frame), NSMaxY(visible) - frame.size.height));
    return frame;
}

static NSView *FlexibleSpacer(void) {
    NSView *spacer = [[NSView alloc] initWithFrame:NSZeroRect];
    spacer.translatesAutoresizingMaskIntoConstraints = NO;
    [spacer setContentHuggingPriority:1 forOrientation:NSLayoutConstraintOrientationHorizontal];
    [spacer setContentCompressionResistancePriority:1 forOrientation:NSLayoutConstraintOrientationHorizontal];
    return spacer;
}

static NSView *VerticalFlexibleSpacer(void) {
    NSView *spacer = [[NSView alloc] initWithFrame:NSZeroRect];
    spacer.translatesAutoresizingMaskIntoConstraints = NO;
    [spacer setContentHuggingPriority:1
                      forOrientation:NSLayoutConstraintOrientationVertical];
    [spacer setContentCompressionResistancePriority:1
                                    forOrientation:NSLayoutConstraintOrientationVertical];
    [spacer.heightAnchor constraintGreaterThanOrEqualToConstant:1].active = YES;
    return spacer;
}

@interface PanelView : NSView
@property(nonatomic, strong) NSColor *fillColor;
@property(nonatomic, strong) NSColor *strokeColor;
@property(nonatomic, assign) CGFloat cornerRadius;
@end

@implementation PanelView

- (instancetype)initWithFrame:(NSRect)frameRect {
    self = [super initWithFrame:frameRect];
    if (self) {
        self.wantsLayer = YES;
        self.translatesAutoresizingMaskIntoConstraints = NO;
        _fillColor = AppPanelColor();
        _strokeColor = AppPanelStrokeColor();
        _cornerRadius = 12.0;
    }
    return self;
}

- (BOOL)wantsUpdateLayer {
    return YES;
}

- (void)updateLayer {
    [super updateLayer];
    self.layer.backgroundColor = self.fillColor.CGColor;
    self.layer.borderColor = self.strokeColor.CGColor;
    self.layer.borderWidth = 1.0;
    self.layer.cornerRadius = self.cornerRadius;
    self.layer.masksToBounds = YES;
}

- (void)viewDidChangeEffectiveAppearance {
    [super viewDidChangeEffectiveAppearance];
    self.needsDisplay = YES;
}

@end

@interface CrateFlowToggleButton : NSButton
@end

@implementation CrateFlowToggleButton

- (instancetype)initWithFrame:(NSRect)frameRect {
    self = [super initWithFrame:frameRect];
    if (!self) {
        return nil;
    }
    self.translatesAutoresizingMaskIntoConstraints = NO;
    self.bordered = NO;
    self.title = @"";
    self.buttonType = NSButtonTypeToggle;
    self.focusRingType = NSFocusRingTypeExterior;
    [self.widthAnchor constraintEqualToConstant:38].active = YES;
    [self.heightAnchor constraintEqualToConstant:22].active = YES;
    [self setAccessibilityRole:NSAccessibilityCheckBoxRole];
    [self setAccessibilityLabel:@"自动转换"];
    return self;
}

- (void)setState:(NSControlStateValue)state {
    [super setState:state];
    self.needsDisplay = YES;
}

- (void)setEnabled:(BOOL)enabled {
    [super setEnabled:enabled];
    self.needsDisplay = YES;
}

- (void)drawRect:(NSRect)dirtyRect {
    BOOL on = self.state == NSControlStateValueOn;
    CGFloat alpha = self.enabled ? 1.0 : 0.42;
    NSRect track = NSInsetRect(self.bounds, 1.0, 2.0);
    CGFloat radius = track.size.height * 0.5;
    NSBezierPath *trackPath = [NSBezierPath
        bezierPathWithRoundedRect:track
                          xRadius:radius
                          yRadius:radius];
    NSColor *trackColor = on
        ? [AppAccentGreen() colorWithAlphaComponent:alpha]
        : [NSColor colorWithWhite:1.0 alpha:(self.enabled ? 0.20 : 0.10)];
    [trackColor setFill];
    [trackPath fill];

    CGFloat knobDiameter = track.size.height - 4.0;
    CGFloat knobX = on
        ? NSMaxX(track) - knobDiameter - 2.0
        : NSMinX(track) + 2.0;
    NSRect knob = NSMakeRect(knobX,
                             track.origin.y + 2.0,
                             knobDiameter,
                             knobDiameter);
    [[NSColor colorWithWhite:1.0 alpha:alpha] setFill];
    [[NSBezierPath bezierPathWithOvalInRect:knob] fill];

    if (self.window.firstResponder == self) {
        NSBezierPath *focus = [NSBezierPath
            bezierPathWithRoundedRect:NSInsetRect(self.bounds, 0.5, 0.5)
                              xRadius:11
                              yRadius:11];
        [[NSColor keyboardFocusIndicatorColor] setStroke];
        focus.lineWidth = 1.5;
        [focus stroke];
    }
}

@end

@interface DJSetButton : NSButton
@property(nonatomic, assign) BOOL sessionActive;
@property(nonatomic, assign) BOOL hovered;
@property(nonatomic, assign) BOOL pressed;
@property(nonatomic, strong) NSTrackingArea *trackingArea;
@property(nonatomic, strong) NSView *startContentView;
@property(nonatomic, strong) NSView *activeContentView;
@end

@implementation DJSetButton

- (instancetype)initWithFrame:(NSRect)frameRect {
    self = [super initWithFrame:frameRect];
    if (!self) return nil;
    self.translatesAutoresizingMaskIntoConstraints = NO;
    self.bordered = NO;
    self.buttonType = NSButtonTypeMomentaryChange;
    self.focusRingType = NSFocusRingTypeExterior;
    self.title = @"";
    self.wantsLayer = YES;
    self.layer.cornerRadius = 7;
    self.layer.borderWidth = 1.0;
    [self.widthAnchor constraintEqualToConstant:112].active = YES;
    [self.heightAnchor constraintEqualToConstant:28].active = YES;
    self.startContentView = [self contentViewWithTitle:@"开始本次演出"
                                                symbol:@"record.circle.fill"
                                                 color:AppBackgroundColor()];
    self.activeContentView = [self contentViewWithTitle:@"结束本次演出"
                                                 symbol:@"stop.circle.fill"
                                                  color:[NSColor systemRedColor]];
    [self addSubview:self.startContentView];
    [self addSubview:self.activeContentView];
    [NSLayoutConstraint activateConstraints:@[
        [self.startContentView.centerXAnchor constraintEqualToAnchor:self.centerXAnchor],
        [self.startContentView.centerYAnchor constraintEqualToAnchor:self.centerYAnchor],
        [self.activeContentView.centerXAnchor constraintEqualToAnchor:self.centerXAnchor],
        [self.activeContentView.centerYAnchor constraintEqualToAnchor:self.centerYAnchor],
    ]];
    self.startContentView.alphaValue = 1.0;
    self.activeContentView.alphaValue = 0.0;
    [self setAccessibilityLabel:@"开始本次演出"];
    [self updateAppearanceWithDuration:0.0];
    return self;
}

- (NSView *)contentViewWithTitle:(NSString *)title
                          symbol:(NSString *)symbol
                           color:(NSColor *)color {
    NSImageView *icon = [[NSImageView alloc] initWithFrame:NSZeroRect];
    icon.translatesAutoresizingMaskIntoConstraints = NO;
    NSImage *image = [NSImage imageWithSystemSymbolName:symbol
                               accessibilityDescription:title];
    icon.image = [image imageWithSymbolConfiguration:
        [NSImageSymbolConfiguration configurationWithPointSize:12
                                                       weight:NSFontWeightSemibold]];
    icon.contentTintColor = color;
    [icon.widthAnchor constraintEqualToConstant:13].active = YES;
    [icon.heightAnchor constraintEqualToConstant:13].active = YES;

    NSTextField *label = MakeLabel(title, 11.5, NSFontWeightSemibold, color);
    label.alignment = NSTextAlignmentCenter;
    NSStackView *stack = [[NSStackView alloc] initWithFrame:NSZeroRect];
    stack.translatesAutoresizingMaskIntoConstraints = NO;
    stack.orientation = NSUserInterfaceLayoutOrientationHorizontal;
    stack.alignment = NSLayoutAttributeCenterY;
    stack.spacing = 5;
    [stack addArrangedSubview:icon];
    [stack addArrangedSubview:label];
    stack.wantsLayer = YES;
    return stack;
}

- (void)setSessionActive:(BOOL)active {
    if (_sessionActive == active) {
        return;
    }
    _sessionActive = active;
    [self setAccessibilityLabel:active ? @"结束本次演出" : @"开始本次演出"];
    [self updateAppearanceWithDuration:0.20];
    [self animateContentView:self.activeContentView visible:active duration:0.18];
    [self animateContentView:self.startContentView visible:!active duration:0.13];
}

- (void)setEnabled:(BOOL)enabled {
    [super setEnabled:enabled];
    [self updateAppearanceWithDuration:0.14];
}

- (void)updateAppearanceWithDuration:(NSTimeInterval)duration {
    NSColor *accent = self.sessionActive ? [NSColor systemRedColor] : AppAccentGreen();
    NSColor *fill;
    NSColor *stroke;
    if (self.sessionActive) {
        CGFloat fillAlpha = self.pressed ? 0.32 : (self.hovered ? 0.23 : 0.14);
        CGFloat strokeAlpha = self.pressed ? 0.78 : (self.hovered ? 0.65 : 0.42);
        fill = [accent colorWithAlphaComponent:fillAlpha];
        stroke = [accent colorWithAlphaComponent:strokeAlpha];
    } else {
        CGFloat fillAlpha = self.pressed ? 0.72 : (self.hovered ? 1.0 : 0.90);
        fill = [accent colorWithAlphaComponent:fillAlpha];
        stroke = [accent colorWithAlphaComponent:0.95];
    }
    CALayer *layer = self.layer;
    CALayer *presentation = (CALayer *)layer.presentationLayer ?: layer;
    CGColorRef fromFill = presentation.backgroundColor ?: layer.backgroundColor;
    CGColorRef fromStroke = presentation.borderColor ?: layer.borderColor;
    CGFloat fromOpacity = presentation.opacity;
    [CATransaction begin];
    [CATransaction setDisableActions:YES];
    layer.backgroundColor = fill.CGColor;
    layer.borderColor = stroke.CGColor;
    [CATransaction commit];
    CGFloat targetOpacity = self.enabled ? 1.0 : 0.78;
    self.alphaValue = targetOpacity;
    if (duration > 0.0 && self.window) {
        CAMediaTimingFunction *curve = [CAMediaTimingFunction
            functionWithControlPoints:0.23 :1.0 :0.32 :1.0];
        if (fromFill) {
            CABasicAnimation *background = [CABasicAnimation animationWithKeyPath:@"backgroundColor"];
            background.fromValue = (__bridge id)fromFill;
            background.toValue = (__bridge id)fill.CGColor;
            background.duration = duration;
            background.timingFunction = curve;
            [layer addAnimation:background forKey:@"crateflow.set.background"];
        }
        if (fromStroke) {
            CABasicAnimation *border = [CABasicAnimation animationWithKeyPath:@"borderColor"];
            border.fromValue = (__bridge id)fromStroke;
            border.toValue = (__bridge id)stroke.CGColor;
            border.duration = duration;
            border.timingFunction = curve;
            [layer addAnimation:border forKey:@"crateflow.set.border"];
        }
        if (fabs(fromOpacity - targetOpacity) > 0.001) {
            CABasicAnimation *opacity = [CABasicAnimation animationWithKeyPath:@"opacity"];
            opacity.fromValue = @(fromOpacity);
            opacity.toValue = @(targetOpacity);
            opacity.duration = duration;
            opacity.timingFunction = curve;
            [layer addAnimation:opacity forKey:@"crateflow.set.opacity"];
        }
    }
}

- (void)animateContentView:(NSView *)view
                   visible:(BOOL)visible
                  duration:(NSTimeInterval)duration {
    CALayer *layer = view.layer;
    CGFloat target = visible ? 1.0 : 0.0;
    CALayer *presentation = (CALayer *)layer.presentationLayer;
    CGFloat from = presentation ? presentation.opacity : layer.opacity;
    layer.opacity = target;
    view.alphaValue = target;
    if (duration > 0.0 && self.window) {
        CABasicAnimation *opacity = [CABasicAnimation animationWithKeyPath:@"opacity"];
        opacity.fromValue = @(from);
        opacity.toValue = @(target);
        opacity.duration = duration;
        opacity.timingFunction = [CAMediaTimingFunction
            functionWithControlPoints:0.23 :1.0 :0.32 :1.0];
        [layer addAnimation:opacity forKey:@"crateflow.set.content"];
    }
}

- (void)animatePressScale:(CGFloat)scale duration:(NSTimeInterval)duration {
    if ([NSWorkspace sharedWorkspace].accessibilityDisplayShouldReduceMotion) {
        return;
    }
    CALayer *layer = self.layer;
    CALayer *presentation = (CALayer *)layer.presentationLayer ?: layer;
    CATransform3D from = presentation.transform;
    CATransform3D to = CATransform3DMakeScale(scale, scale, 1.0);
    [CATransaction begin];
    [CATransaction setDisableActions:YES];
    layer.transform = to;
    [CATransaction commit];
    if (duration > 0.0 && self.window) {
        CABasicAnimation *transform = [CABasicAnimation animationWithKeyPath:@"transform"];
        transform.fromValue = [NSValue valueWithCATransform3D:from];
        transform.toValue = [NSValue valueWithCATransform3D:to];
        transform.duration = duration;
        transform.timingFunction = [CAMediaTimingFunction
            functionWithControlPoints:0.23 :1.0 :0.32 :1.0];
        [layer addAnimation:transform forKey:@"crateflow.set.scale"];
    }
}

- (BOOL)acceptsFirstMouse:(NSEvent *)event {
    return YES;
}

- (void)updateTrackingAreas {
    [super updateTrackingAreas];
    if (self.trackingArea) {
        [self removeTrackingArea:self.trackingArea];
    }
    self.trackingArea = [[NSTrackingArea alloc]
        initWithRect:NSZeroRect
             options:NSTrackingMouseEnteredAndExited
                   | NSTrackingActiveAlways
                   | NSTrackingInVisibleRect
               owner:self
            userInfo:nil];
    [self addTrackingArea:self.trackingArea];
}

- (void)resetCursorRects {
    [super resetCursorRects];
    [self addCursorRect:self.bounds cursor:NSCursor.pointingHandCursor];
}

- (void)mouseEntered:(NSEvent *)event {
    self.hovered = YES;
    [self updateAppearanceWithDuration:0.12];
}

- (void)mouseExited:(NSEvent *)event {
    self.hovered = NO;
    self.pressed = NO;
    [self updateAppearanceWithDuration:0.14];
}

- (void)mouseDown:(NSEvent *)event {
    self.pressed = YES;
    [self updateAppearanceWithDuration:0.08];
    [self animatePressScale:0.97 duration:0.09];
    [super mouseDown:event];
    self.pressed = NO;
    [self updateAppearanceWithDuration:0.18];
    [self animatePressScale:1.0 duration:0.18];
}

- (NSView *)hitTest:(NSPoint)point {
    NSPoint local = [self convertPoint:point fromView:self.superview];
    return NSPointInRect(local, self.bounds) ? self : nil;
}

@end

@interface BadgeView : NSView
@property(nonatomic, copy) NSString *stringValue;
@property(nonatomic, strong) NSColor *textColor;
- (instancetype)initWithText:(NSString *)text
                        font:(NSFont *)font
                   textColor:(NSColor *)textColor
                   fillColor:(NSColor *)fillColor;
- (void)setFillColor:(NSColor *)fillColor;
@end

@implementation BadgeView {
    NSTextField *_label;
    NSColor *_fillColor;
}

- (instancetype)initWithText:(NSString *)text
                        font:(NSFont *)font
                   textColor:(NSColor *)textColor
                   fillColor:(NSColor *)fillColor {
    self = [super initWithFrame:NSZeroRect];
    if (!self) {
        return nil;
    }
    self.translatesAutoresizingMaskIntoConstraints = NO;
    self.wantsLayer = YES;
    self.layer.masksToBounds = YES;
    self.layer.borderWidth = 0.8;
    _fillColor = fillColor ?: AppPanelColor();
    self.layer.backgroundColor = _fillColor.CGColor;
    self.layer.borderColor =
        [(textColor ?: AppTextSecondary()) colorWithAlphaComponent:0.42].CGColor;

    NSFont *resolvedFont =
        font ?: [NSFont systemFontOfSize:10 weight:NSFontWeightSemibold];
    _label = MakeLabel(text,
                       resolvedFont.pointSize,
                       NSFontWeightSemibold,
                       textColor ?: AppTextSecondary());
    _label.font = resolvedFont;
    _label.alignment = NSTextAlignmentCenter;
    [self addSubview:_label];
    [NSLayoutConstraint activateConstraints:@[
        [_label.centerXAnchor constraintEqualToAnchor:self.centerXAnchor],
        [_label.firstBaselineAnchor constraintEqualToAnchor:self.centerYAnchor
                                                  constant:resolvedFont.capHeight * 0.5],
    ]];
    [self setAccessibilityRole:NSAccessibilityStaticTextRole];
    self.stringValue = text ?: @"";
    return self;
}

- (void)setFrameSize:(NSSize)newSize {
    [super setFrameSize:newSize];
    self.layer.cornerRadius = MIN(newSize.width, newSize.height) * 0.5;
}

- (NSString *)stringValue {
    return _label.stringValue;
}

- (void)setStringValue:(NSString *)stringValue {
    _label.stringValue = stringValue ?: @"";
    self.accessibilityLabel = _label.stringValue;
}

- (NSColor *)textColor {
    return _label.textColor;
}

- (void)setTextColor:(NSColor *)textColor {
    _label.textColor = textColor ?: AppTextSecondary();
    self.layer.borderColor =
        [(textColor ?: AppTextSecondary()) colorWithAlphaComponent:0.42].CGColor;
}

- (void)setFillColor:(NSColor *)fillColor {
    _fillColor = fillColor ?: AppPanelColor();
    self.layer.backgroundColor = _fillColor.CGColor;
}

@end

@interface EnergyBandTileButton : NSButton
@property(nonatomic, assign) NSInteger bandNumber;
@property(nonatomic, assign) NSInteger anchorCount;
@property(nonatomic, assign) NSInteger maxAnchorCount;
@property(nonatomic, assign) BOOL currentBand;
@property(nonatomic, assign) BOOL hovered;
@property(nonatomic, assign) BOOL pressed;
@property(nonatomic, strong) NSColor *bandColor;
- (instancetype)initWithBandNumber:(NSInteger)bandNumber
                             color:(NSColor *)color;
@end

@implementation EnergyBandTileButton {
    NSTrackingArea *_hoverTrackingArea;
}

- (instancetype)initWithBandNumber:(NSInteger)bandNumber
                             color:(NSColor *)color {
    self = [super initWithFrame:NSZeroRect];
    if (!self) {
        return nil;
    }
    self.translatesAutoresizingMaskIntoConstraints = NO;
    self.bordered = NO;
    self.buttonType = NSButtonTypeMomentaryChange;
    self.focusRingType = NSFocusRingTypeNone;
    self.title = @"";
    self.image = nil;
    _bandNumber = bandNumber;
    _bandColor = color ?: AppAccentCyan();
    [self setContentHuggingPriority:1
                     forOrientation:NSLayoutConstraintOrientationHorizontal];
    [self setContentCompressionResistancePriority:1
                                   forOrientation:NSLayoutConstraintOrientationHorizontal];
    [self.heightAnchor constraintEqualToConstant:54].active = YES;
    [self updateAccessibilitySummary];
    return self;
}

- (BOOL)isFlipped {
    return YES;
}

- (void)setBandColor:(NSColor *)bandColor {
    _bandColor = bandColor ?: AppAccentCyan();
    self.needsDisplay = YES;
}

- (void)setAnchorCount:(NSInteger)anchorCount {
    _anchorCount = anchorCount;
    self.needsDisplay = YES;
    [self updateAccessibilitySummary];
}

- (void)setMaxAnchorCount:(NSInteger)maxAnchorCount {
    _maxAnchorCount = maxAnchorCount;
    self.needsDisplay = YES;
}

- (void)setCurrentBand:(BOOL)currentBand {
    _currentBand = currentBand;
    self.needsDisplay = YES;
    [self updateAccessibilitySummary];
}

- (void)setHovered:(BOOL)hovered {
    _hovered = hovered;
    self.needsDisplay = YES;
}

- (void)setPressed:(BOOL)pressed {
    _pressed = pressed;
    self.needsDisplay = YES;
}

- (void)updateAccessibilitySummary {
    NSString *label = [NSString stringWithFormat:@"%ld 档，%ld 首锚点%@",
        (long)self.bandNumber,
        (long)self.anchorCount,
        self.currentBand ? @"，当前歌曲已标为此档" : @""];
    [self setAccessibilityLabel:label];
}

- (void)updateTrackingAreas {
    [super updateTrackingAreas];
    if (_hoverTrackingArea) {
        [self removeTrackingArea:_hoverTrackingArea];
    }
    _hoverTrackingArea = [[NSTrackingArea alloc]
        initWithRect:NSZeroRect
             options:NSTrackingMouseEnteredAndExited
                   | NSTrackingActiveAlways
                   | NSTrackingInVisibleRect
               owner:self
            userInfo:nil];
    [self addTrackingArea:_hoverTrackingArea];
}

- (void)resetCursorRects {
    [super resetCursorRects];
    [self addCursorRect:self.bounds cursor:NSCursor.pointingHandCursor];
}

- (BOOL)acceptsFirstMouse:(NSEvent *)event {
    return YES;
}

- (void)mouseEntered:(NSEvent *)event {
    self.hovered = YES;
}

- (void)mouseExited:(NSEvent *)event {
    self.hovered = NO;
    self.pressed = NO;
}

- (void)mouseDown:(NSEvent *)event {
    self.pressed = YES;
    [super mouseDown:event];
    self.pressed = NO;
}

- (void)drawRect:(NSRect)dirtyRect {
    NSRect bounds = self.bounds;
    if (NSIsEmptyRect(bounds)) {
        return;
    }
    NSColor *color = self.bandColor ?: AppAccentCyan();
    BOOL active = self.currentBand;

    NSRect rect = NSInsetRect(bounds, 0.5, 0.5);
    NSBezierPath *path = [NSBezierPath bezierPathWithRoundedRect:rect
                                                         xRadius:7.0
                                                         yRadius:7.0];
    NSColor *fillColor;
    NSColor *strokeColor;
    if (active) {
        fillColor = [color colorWithAlphaComponent:
            self.pressed ? 0.36 : (self.hovered ? 0.30 : 0.24)];
        strokeColor = [color colorWithAlphaComponent:0.88];
    } else if (self.pressed) {
        fillColor = [color colorWithAlphaComponent:0.22];
        strokeColor = [color colorWithAlphaComponent:0.55];
    } else if (self.hovered) {
        fillColor = [color colorWithAlphaComponent:0.13];
        strokeColor = [color colorWithAlphaComponent:0.45];
    } else {
        fillColor = [NSColor colorWithWhite:1.0 alpha:0.055];
        strokeColor = [NSColor colorWithWhite:1.0 alpha:0.09];
    }
    [fillColor setFill];
    [path fill];
    [strokeColor setStroke];
    path.lineWidth = 1.0;
    [path stroke];

    CGFloat width = bounds.size.width;
    CGFloat padX = 7.0;

    NSAttributedString *number = [[NSAttributedString alloc] initWithString:
        [NSString stringWithFormat:@"%ld", (long)self.bandNumber]
        attributes:@{
            NSFontAttributeName:
                [NSFont monospacedDigitSystemFontOfSize:16 weight:NSFontWeightBold],
            NSForegroundColorAttributeName: active
                ? color : [color colorWithAlphaComponent:0.92],
        }];
    [number drawWithRect:NSMakeRect(padX, 4.0, width - padX * 2.0, 20.0)
                 options:NSStringDrawingUsesLineFragmentOrigin];

    if (active) {
        // Hand-drawn check mark so the selected band reads at a glance.
        CGFloat markX = width - padX - 9.0;
        CGFloat markY = 10.0;
        NSBezierPath *check = [NSBezierPath bezierPath];
        [check moveToPoint:NSMakePoint(markX, markY + 4.0)];
        [check lineToPoint:NSMakePoint(markX + 3.0, markY + 7.2)];
        [check lineToPoint:NSMakePoint(markX + 8.6, markY + 1.4)];
        check.lineWidth = 1.7;
        check.lineCapStyle = NSLineCapStyleRound;
        check.lineJoinStyle = NSLineJoinStyleRound;
        [[color colorWithAlphaComponent:0.95] setStroke];
        [check stroke];
    }

    NSString *countText = [NSString stringWithFormat:@"%ld 首",
        (long)self.anchorCount];
    NSColor *countColor = active
        ? color
        : (self.anchorCount > 0 ? AppTextSecondary() : AppTextMuted());
    NSAttributedString *count = [[NSAttributedString alloc] initWithString:countText
        attributes:@{
            NSFontAttributeName:
                [NSFont monospacedDigitSystemFontOfSize:10.5 weight:NSFontWeightMedium],
            NSForegroundColorAttributeName: countColor,
        }];
    [count drawWithRect:NSMakeRect(padX, 24.0, width - padX * 2.0, 15.0)
                options:NSStringDrawingUsesLineFragmentOrigin
                  | NSStringDrawingTruncatesLastVisibleLine];

    CGFloat barHeight = 4.0;
    NSRect track = NSMakeRect(padX,
                              bounds.size.height - barHeight - 8.0,
                              width - padX * 2.0,
                              barHeight);
    NSBezierPath *trackPath = [NSBezierPath bezierPathWithRoundedRect:track
                                                              xRadius:barHeight * 0.5
                                                              yRadius:barHeight * 0.5];
    [[NSColor colorWithWhite:1.0 alpha:0.08] setFill];
    [trackPath fill];
    if (self.anchorCount > 0 && self.maxAnchorCount > 0) {
        CGFloat ratio = MIN(1.0,
            (CGFloat)self.anchorCount / (CGFloat)self.maxAnchorCount);
        CGFloat fillWidth = MAX(barHeight, track.size.width * ratio);
        NSRect fillRect = NSMakeRect(track.origin.x,
                                     track.origin.y,
                                     fillWidth,
                                     barHeight);
        NSBezierPath *fillPath = [NSBezierPath bezierPathWithRoundedRect:fillRect
                                                                 xRadius:barHeight * 0.5
                                                                 yRadius:barHeight * 0.5];
        [[color colorWithAlphaComponent:active ? 1.0 : 0.72] setFill];
        [fillPath fill];
    }
}

@end

@interface EnergyGradientBarView : NSView
@property(nonatomic, assign) double progress;
@property(nonatomic, assign) BOOL showsTrack;
@end

@implementation EnergyGradientBarView

- (void)setProgress:(double)progress {
    double clamped = MAX(0.0, MIN(1.0, progress));
    if (fabs(clamped - _progress) < 0.0001) {
        return;
    }
    _progress = clamped;
    self.needsDisplay = YES;
}

- (void)setShowsTrack:(BOOL)showsTrack {
    _showsTrack = showsTrack;
    self.needsDisplay = YES;
}

- (void)drawRect:(NSRect)dirtyRect {
    NSRect bounds = self.bounds;
    if (NSIsEmptyRect(bounds)) {
        return;
    }
    CGFloat radius = bounds.size.height * 0.5;
    if (self.showsTrack) {
        NSBezierPath *track = [NSBezierPath bezierPathWithRoundedRect:bounds
                                                              xRadius:radius
                                                              yRadius:radius];
        [[NSColor colorWithWhite:1.0 alpha:0.08] setFill];
        [track fill];
    }
    double progress = self.progress;
    if (progress <= 0.0) {
        return;
    }
    CGFloat fillWidth = bounds.size.width * (CGFloat)progress;
    fillWidth = MIN(bounds.size.width, MAX(bounds.size.height, fillWidth));
    NSRect fillRect = NSMakeRect(bounds.origin.x,
                                 bounds.origin.y,
                                 fillWidth,
                                 bounds.size.height);
    NSBezierPath *clipPath = [NSBezierPath bezierPathWithRoundedRect:fillRect
                                                             xRadius:radius
                                                             yRadius:radius];
    static NSGradient *gradient;
    static dispatch_once_t onceToken;
    dispatch_once(&onceToken, ^{
        gradient = [[NSGradient alloc] initWithColors:CalibrationBandColors()];
    });
    [NSGraphicsContext saveGraphicsState];
    [clipPath addClip];
    [gradient drawInRect:bounds angle:0.0];
    [NSGraphicsContext restoreGraphicsState];
}

@end

@interface FlippedView : NSView
@end

@implementation FlippedView
- (BOOL)isFlipped {
    return YES;
}
@end

@interface RecommendationRowView : NSView <NSDraggingSource>
@property(nonatomic, copy) NSString *filePath;
@property(nonatomic, strong) NSDictionary *item;
@property(nonatomic, copy) NSString *reasonText;
@property(nonatomic, copy) NSString *explanationText;
@property(nonatomic, weak) id target;
@property(nonatomic, assign) SEL action;
@property(nonatomic, weak) id doubleTarget;
@property(nonatomic, assign) SEL doubleAction;
@property(nonatomic, weak) id feedbackTarget;
@property(nonatomic, assign) SEL feedbackGoodAction;
@property(nonatomic, assign) SEL feedbackBadAction;
@property(nonatomic, assign) SEL feedbackBlockAction;
@property(nonatomic, assign) NSInteger loadDeck;
@property(nonatomic, assign) NSUInteger mouseDownClickCount;
@property(nonatomic, assign) BOOL hovered;
@property(nonatomic, assign) BOOL dragStarted;
@property(nonatomic, assign) NSPoint mouseDownPoint;
@property(nonatomic, strong) NSTrackingArea *trackingArea;
- (instancetype)initWithItem:(NSDictionary *)item
                   coverImage:(NSImage *)coverImage
                      target:(id)target
                      action:(SEL)action
                doubleTarget:(id)doubleTarget
                doubleAction:(SEL)doubleAction
                    loadDeck:(NSInteger)loadDeck;
- (void)performSingleClick;
@end

@implementation RecommendationRowView

- (instancetype)initWithItem:(NSDictionary *)item
                   coverImage:(NSImage *)coverImage
                      target:(id)target
                      action:(SEL)action
                doubleTarget:(id)doubleTarget
                doubleAction:(SEL)doubleAction
                    loadDeck:(NSInteger)loadDeck {
    self = [super initWithFrame:NSZeroRect];
    if (!self) {
        return nil;
    }
    self.translatesAutoresizingMaskIntoConstraints = NO;
    self.item = item;
    self.target = target;
    self.action = action;
    self.doubleTarget = doubleTarget;
    self.doubleAction = doubleAction;
    self.loadDeck = loadDeck;
    self.filePath = [item[@"file_path"] isKindOfClass:[NSString class]]
        ? item[@"file_path"] : @"";

    NSString *artist = [item[@"artist"] isKindOfClass:[NSString class]]
        ? item[@"artist"] : @"";
    NSString *title = [item[@"display_title"] isKindOfClass:[NSString class]]
        ? item[@"display_title"]
        : ([item[@"title"] isKindOfClass:[NSString class]] ? item[@"title"] : @"");
    if (title.length == 0) {
        title = @"未知曲目";
    }
    NSString *artistText = artist.length > 0 ? artist : @"未知歌手";
    NSString *camelot = [item[@"camelot"] isKindOfClass:[NSString class]]
        ? item[@"camelot"] : @"";
    NSInteger keyNumber = [item[@"camelot_number"] integerValue];
    NSColor *keyColor = CamelotKeyColor(keyNumber);
    NSInteger match = [item[@"match"] integerValue];
    NSString *keyLabel = [item[@"key_label"] isKindOfClass:[NSString class]]
        ? item[@"key_label"] : @"";
    NSString *bpmLabel = [item[@"bpm_label"] isKindOfClass:[NSString class]]
        ? item[@"bpm_label"] : @"";
    NSString *styleName = [item[@"style_display"] isKindOfClass:[NSString class]]
        ? item[@"style_display"] : @"";
    NSString *energyTrend = [item[@"energy_trend_label"] isKindOfClass:[NSString class]]
        ? item[@"energy_trend_label"] : @"";
    double bpm = [item[@"bpm"] doubleValue];
    double effectiveBPM = [item[@"effective_bpm"] doubleValue];
    double displayBPM = effectiveBPM > 0.0 ? effectiveBPM : bpm;
    NSInteger playCount = [item[@"play_count"] integerValue];
    NSString *bpmText = FormatBPMLabel(displayBPM);
    NSMutableArray<NSString *> *detailParts = [NSMutableArray array];
    if (keyLabel.length > 0) {
        [detailParts addObject:keyLabel];
    }
    NSNumber *rampStep = [item[@"ramp_step_bpm"] isKindOfClass:[NSNumber class]]
        ? item[@"ramp_step_bpm"] : nil;
    if ([item[@"ramp_primary"] boolValue] && rampStep.doubleValue > 0.0) {
        NSString *prefix = (bpmLabel.length > 0 && ![bpmLabel isEqualToString:@"直混"])
            ? [bpmLabel stringByAppendingString:@" "]
            : @"";
        [detailParts addObject:[NSString stringWithFormat:@"%@+%@ BPM",
                                                          prefix,
                                                          FormatBPMNumber(rampStep.doubleValue)]];
    } else if (bpmLabel.length > 0 && ![bpmLabel isEqualToString:@"直混"]) {
        [detailParts addObject:bpmLabel];
    }
    if (energyTrend.length > 0) {
        [detailParts addObject:energyTrend];
    }
    if (playCount > 0) {
        [detailParts addObject:[NSString stringWithFormat:@"播 %ld", (long)playCount]];
    }
    NSString *detail = [detailParts componentsJoinedByString:@" · "];
    NSString *reason = [item[@"reason"] isKindOfClass:[NSString class]]
        ? item[@"reason"] : @"";
    NSString *explanation = [item[@"explanation"] isKindOfClass:[NSString class]]
        ? item[@"explanation"] : reason;
    self.reasonText = reason;
    self.explanationText = explanation.length > 0 ? explanation : reason;
    if (styleName.length > 0) {
        reason = [reason stringByReplacingOccurrencesOfString:
            [NSString stringWithFormat:@" · %@", styleName]
                                                  withString:@""];
    }
    NSString *doubleClickHint = self.loadDeck > 0
        ? [NSString stringWithFormat:@"双击加载到 D%ld（不播放）", (long)self.loadDeck]
        : @"双击加载到对侧 Deck";
    NSString *interactionHint = [NSString stringWithFormat:
        @"%@ ／ 拖到 Deck ／ 单击复制路径 ／ 右键反馈", doubleClickHint];
    self.toolTip = explanation.length > 0
        ? [NSString stringWithFormat:@"%@\n%@", explanation, interactionHint]
        : interactionHint;
    [self setAccessibilityRole:NSAccessibilityButtonRole];
    [self setAccessibilityLabel:detail.length > 0
        ? [NSString stringWithFormat:@"%@，%@，%@，%@", title, bpmText, artistText, detail]
        : [NSString stringWithFormat:@"%@，%@，%@", title, bpmText, artistText]];
    [self setAccessibilityHelp:[NSString stringWithFormat:
        @"%@，拖到 Deck，或单击复制路径", doubleClickHint]];

    NSImageView *coverView = [[NSImageView alloc] initWithFrame:NSZeroRect];
    coverView.translatesAutoresizingMaskIntoConstraints = NO;
    coverView.wantsLayer = YES;
    coverView.layer.cornerRadius = 5;
    coverView.layer.masksToBounds = YES;
    coverView.layer.backgroundColor = [NSColor colorWithWhite:1.0 alpha:0.07].CGColor;
    if (coverImage) {
        coverView.image = coverImage;
        coverView.imageScaling = NSImageScaleAxesIndependently;
    } else {
        NSImage *placeholder = [NSImage imageWithSystemSymbolName:@"music.note"
                                       accessibilityDescription:nil];
        coverView.image = [placeholder imageWithSymbolConfiguration:
            [NSImageSymbolConfiguration configurationWithPointSize:15 weight:NSFontWeightMedium]];
        coverView.contentTintColor = [NSColor tertiaryLabelColor];
        coverView.imageScaling = NSImageScaleProportionallyUpOrDown;
    }

    BadgeView *keyBadge = [[BadgeView alloc]
        initWithText:camelot.length > 0 ? camelot : @"--"
                font:[NSFont monospacedSystemFontOfSize:9.5 weight:NSFontWeightBold]
           textColor:keyColor
           fillColor:[keyColor colorWithAlphaComponent:0.20]];

    NSTextField *titleLabel = MakeLabel(title,
                                        12.0,
                                        NSFontWeightSemibold,
                                        AppTextPrimary());
    titleLabel.alignment = NSTextAlignmentLeft;
    titleLabel.lineBreakMode = NSLineBreakByTruncatingTail;
    [titleLabel setContentCompressionResistancePriority:NSLayoutPriorityDefaultLow
                                         forOrientation:NSLayoutConstraintOrientationHorizontal];
    titleLabel.toolTip = title;

    NSTextField *bpmBadge = MakeLabel(bpmText,
                                      9.5,
                                      NSFontWeightSemibold,
                                      AppAccentCyan());
    bpmBadge.font = [NSFont monospacedDigitSystemFontOfSize:9.5 weight:NSFontWeightSemibold];
    bpmBadge.alignment = NSTextAlignmentRight;
    [bpmBadge setContentHuggingPriority:NSLayoutPriorityRequired
                        forOrientation:NSLayoutConstraintOrientationHorizontal];
    [bpmBadge setContentCompressionResistancePriority:NSLayoutPriorityRequired
                                      forOrientation:NSLayoutConstraintOrientationHorizontal];
    NSStackView *titleRow = [NSStackView stackViewWithViews:@[
        titleLabel,
        FlexibleSpacer(),
        bpmBadge,
    ]];
    titleRow.translatesAutoresizingMaskIntoConstraints = NO;
    titleRow.orientation = NSUserInterfaceLayoutOrientationHorizontal;
    titleRow.alignment = NSLayoutAttributeCenterY;
    titleRow.spacing = 5;

    NSTextField *artistLabel = MakeLabel(artistText,
                                         10.0,
                                         NSFontWeightRegular,
                                         AppTextSecondary());
    artistLabel.alignment = NSTextAlignmentLeft;
    artistLabel.lineBreakMode = NSLineBreakByTruncatingTail;
    [artistLabel setContentCompressionResistancePriority:NSLayoutPriorityDefaultLow
                                           forOrientation:NSLayoutConstraintOrientationHorizontal];
    artistLabel.toolTip = artistText;

    NSTextField *detailLabel = MakeLabel(detail,
                                         9.5,
                                         NSFontWeightMedium,
                                         AppTextMuted());
    detailLabel.alignment = NSTextAlignmentLeft;
    detailLabel.lineBreakMode = NSLineBreakByTruncatingTail;
    detailLabel.hidden = detail.length == 0;
    [detailLabel setContentCompressionResistancePriority:NSLayoutPriorityDefaultLow
                                           forOrientation:NSLayoutConstraintOrientationHorizontal];
    NSStackView *textStack = [NSStackView stackViewWithViews:@[
        titleRow,
        artistLabel,
        detailLabel,
    ]];
    textStack.translatesAutoresizingMaskIntoConstraints = NO;
    textStack.orientation = NSUserInterfaceLayoutOrientationVertical;
    textStack.alignment = NSLayoutAttributeLeading;
    textStack.spacing = 1;

    NSTextField *scoreLabel = MakeLabel([NSString stringWithFormat:@"%ld%%", (long)match],
                                        11,
                                        NSFontWeightSemibold,
                                        keyColor);
    scoreLabel.alignment = NSTextAlignmentRight;
    [scoreLabel setContentHuggingPriority:NSLayoutPriorityRequired
                           forOrientation:NSLayoutConstraintOrientationHorizontal];

    NSImageView *dragIcon = [[NSImageView alloc] initWithFrame:NSZeroRect];
    dragIcon.translatesAutoresizingMaskIntoConstraints = NO;
    NSImage *dragImage = [NSImage imageWithSystemSymbolName:@"line.3.horizontal"
                                   accessibilityDescription:@"拖到 Deck"];
    dragIcon.image = [dragImage imageWithSymbolConfiguration:
        [NSImageSymbolConfiguration configurationWithPointSize:10 weight:NSFontWeightSemibold]];
    dragIcon.contentTintColor = [NSColor tertiaryLabelColor];

    NSButton *infoButton = [NSButton buttonWithImage:
        [NSImage imageWithSystemSymbolName:@"info.circle"
                      accessibilityDescription:@"推荐原因"]
                                              target:self
                                              action:@selector(showExplanation:)];
    infoButton.translatesAutoresizingMaskIntoConstraints = NO;
    infoButton.bordered = NO;
    infoButton.focusRingType = NSFocusRingTypeNone;
    infoButton.contentTintColor = AppTextMuted();
    infoButton.toolTip = @"查看推荐原因";
    [infoButton setAccessibilityLabel:@"查看推荐原因"];

    [self addSubview:coverView];
    [self addSubview:keyBadge];
    [self addSubview:textStack];
    [self addSubview:scoreLabel];
    [self addSubview:infoButton];
    [self addSubview:dragIcon];
    [NSLayoutConstraint activateConstraints:@[
        [self.heightAnchor constraintEqualToConstant:50],
        [coverView.leadingAnchor constraintEqualToAnchor:self.leadingAnchor constant:7],
        [coverView.centerYAnchor constraintEqualToAnchor:self.centerYAnchor],
        [coverView.widthAnchor constraintEqualToConstant:34],
        [coverView.heightAnchor constraintEqualToConstant:34],
        [keyBadge.leadingAnchor constraintEqualToAnchor:coverView.trailingAnchor constant:6],
        [keyBadge.centerYAnchor constraintEqualToAnchor:self.centerYAnchor],
        [keyBadge.widthAnchor constraintEqualToConstant:32],
        [keyBadge.heightAnchor constraintEqualToConstant:18],
        [textStack.leadingAnchor constraintEqualToAnchor:keyBadge.trailingAnchor constant:6],
        [textStack.centerYAnchor constraintEqualToAnchor:self.centerYAnchor],
        [textStack.trailingAnchor constraintEqualToAnchor:scoreLabel.leadingAnchor constant:-5],
        [titleRow.widthAnchor constraintEqualToAnchor:textStack.widthAnchor],
        [artistLabel.widthAnchor constraintEqualToAnchor:textStack.widthAnchor],
        [detailLabel.widthAnchor constraintEqualToAnchor:textStack.widthAnchor],
        [scoreLabel.centerYAnchor constraintEqualToAnchor:self.centerYAnchor],
        [scoreLabel.trailingAnchor constraintEqualToAnchor:infoButton.leadingAnchor constant:-4],
        [scoreLabel.widthAnchor constraintGreaterThanOrEqualToConstant:32],
        [infoButton.centerYAnchor constraintEqualToAnchor:self.centerYAnchor],
        [infoButton.trailingAnchor constraintEqualToAnchor:dragIcon.leadingAnchor constant:-3],
        [infoButton.widthAnchor constraintEqualToConstant:15],
        [infoButton.heightAnchor constraintEqualToConstant:15],
        [dragIcon.centerYAnchor constraintEqualToAnchor:self.centerYAnchor],
        [dragIcon.trailingAnchor constraintEqualToAnchor:self.trailingAnchor constant:-7],
        [dragIcon.widthAnchor constraintEqualToConstant:12],
        [dragIcon.heightAnchor constraintEqualToConstant:12],
    ]];
    return self;
}

- (void)updateTrackingAreas {
    [super updateTrackingAreas];
    if (self.trackingArea) {
        [self removeTrackingArea:self.trackingArea];
    }
    self.trackingArea = [[NSTrackingArea alloc]
        initWithRect:NSZeroRect
             options:NSTrackingMouseEnteredAndExited
                   | NSTrackingActiveAlways
                   | NSTrackingInVisibleRect
               owner:self
            userInfo:nil];
    [self addTrackingArea:self.trackingArea];
}

- (void)mouseEntered:(NSEvent *)event {
    self.hovered = YES;
    self.needsDisplay = YES;
}

- (void)mouseExited:(NSEvent *)event {
    self.hovered = NO;
    self.needsDisplay = YES;
}

- (void)drawRect:(NSRect)dirtyRect {
    [super drawRect:dirtyRect];
    NSColor *fill = self.hovered
        ? [NSColor colorWithWhite:1.0 alpha:0.075]
        : [NSColor colorWithWhite:1.0 alpha:0.035];
    NSBezierPath *path = [NSBezierPath
        bezierPathWithRoundedRect:NSInsetRect(self.bounds, 0.5, 0.5)
                          xRadius:7
                          yRadius:7];
    [fill setFill];
    [path fill];
    if (self.hovered) {
        [[AppAccentCyan() colorWithAlphaComponent:0.16] setStroke];
        path.lineWidth = 0.8;
        [path stroke];
    }
}

- (NSView *)hitTest:(NSPoint)point {
    NSView *hit = [super hitTest:point];
    if (hit && [hit isKindOfClass:[NSButton class]]) {
        return hit;
    }
    NSPoint local = [self convertPoint:point fromView:self.superview];
    return NSPointInRect(local, self.bounds) ? self : nil;
}

- (NSMenu *)menuForEvent:(NSEvent *)event {
    if (!self.feedbackTarget || !self.item
        || !self.feedbackGoodAction
        || !self.feedbackBadAction
        || !self.feedbackBlockAction) {
        return nil;
    }
    NSMenu *menu = [[NSMenu alloc] initWithTitle:@"推荐反馈"];
    NSArray *entries = @[
        @[@"适合接在这首后面", NSStringFromSelector(self.feedbackGoodAction)],
        @[@"不太适合", NSStringFromSelector(self.feedbackBadAction)],
        @[@"以后别推荐这个衔接", NSStringFromSelector(self.feedbackBlockAction)],
    ];
    for (NSArray *entry in entries) {
        if ([entry count] < 2) {
            continue;
        }
        NSMenuItem *item = [[NSMenuItem alloc] initWithTitle:entry[0]
                                                       action:NSSelectorFromString(entry[1])
                                                keyEquivalent:@""];
        item.target = self.feedbackTarget;
        item.representedObject = self.item;
        [menu addItem:item];
    }
    return menu;
}

- (void)showExplanation:(id)sender {
    NSString *text = self.explanationText.length > 0
        ? self.explanationText
        : (self.reasonText.length > 0 ? self.reasonText : @"暂无推荐原因");
    NSAlert *alert = [[NSAlert alloc] init];
    alert.messageText = @"推荐原因";
    alert.informativeText = text;
    [alert addButtonWithTitle:@"知道了"];
    RunAlertPreservingFrontmostApplication(alert);
}

- (BOOL)mouseDownCanMoveWindow {
    return NO;
}

- (BOOL)acceptsFirstMouse:(NSEvent *)event {
    return YES;
}

- (void)dealloc {
    [NSObject cancelPreviousPerformRequestsWithTarget:self];
}

- (void)mouseDown:(NSEvent *)event {
    self.dragStarted = NO;
    self.mouseDownClickCount = event.clickCount;
    self.mouseDownPoint = [self convertPoint:event.locationInWindow fromView:nil];
    if (event.clickCount >= 2) {
        [NSObject cancelPreviousPerformRequestsWithTarget:self
                                                selector:@selector(performSingleClick)
                                                  object:nil];
    }
}

- (void)mouseDragged:(NSEvent *)event {
    if (self.dragStarted || self.filePath.length == 0) {
        return;
    }
    NSPoint point = [self convertPoint:event.locationInWindow fromView:nil];
    if (hypot(point.x - self.mouseDownPoint.x, point.y - self.mouseDownPoint.y) < 4.0) {
        return;
    }
    [NSObject cancelPreviousPerformRequestsWithTarget:self
                                            selector:@selector(performSingleClick)
                                              object:nil];
    self.dragStarted = YES;
    NSURL *fileURL = [NSURL fileURLWithPath:self.filePath];
    NSPasteboardItem *pasteboardItem = [[NSPasteboardItem alloc] init];
    [pasteboardItem setString:fileURL.absoluteString forType:NSPasteboardTypeFileURL];
    [pasteboardItem setString:fileURL.absoluteString forType:NSPasteboardTypeURL];
    [pasteboardItem setString:self.filePath forType:NSPasteboardTypeString];
    NSData *legacyFileList = [NSPropertyListSerialization
        dataWithPropertyList:@[self.filePath]
                      format:NSPropertyListBinaryFormat_v1_0
                     options:0
                       error:nil];
    if (legacyFileList) {
        [pasteboardItem setData:legacyFileList
                         forType:@"NSFilenamesPboardType"];
    }
    NSDraggingItem *dragItem = [[NSDraggingItem alloc] initWithPasteboardWriter:pasteboardItem];
    NSBitmapImageRep *bitmap = [self bitmapImageRepForCachingDisplayInRect:self.bounds];
    NSImage *snapshot = nil;
    if (bitmap) {
        [self cacheDisplayInRect:self.bounds toBitmapImageRep:bitmap];
        snapshot = [[NSImage alloc] initWithSize:self.bounds.size];
        [snapshot addRepresentation:bitmap];
    }
    [dragItem setDraggingFrame:self.bounds contents:snapshot];
    [self beginDraggingSessionWithItems:@[dragItem] event:event source:self];
}

- (void)performSingleClick {
    if (!self.dragStarted && self.target && self.action) {
        [NSApp sendAction:self.action to:self.target from:self];
    }
}

- (void)mouseUp:(NSEvent *)event {
    if (self.dragStarted) {
        return;
    }
    if (self.mouseDownClickCount >= 2) {
        if (self.doubleTarget && self.doubleAction) {
            [NSApp sendAction:self.doubleAction to:self.doubleTarget from:self];
        }
        return;
    }
    if (self.doubleTarget && self.doubleAction) {
        [NSObject cancelPreviousPerformRequestsWithTarget:self
                                                selector:@selector(performSingleClick)
                                                  object:nil];
        [self performSelector:@selector(performSingleClick)
                   withObject:nil
                   afterDelay:[NSEvent doubleClickInterval]];
    } else if (self.target && self.action) {
        [self performSingleClick];
    }
}

- (BOOL)accessibilityPerformPress {
    if (self.target && self.action) {
        [NSApp sendAction:self.action to:self.target from:self];
        return YES;
    }
    return NO;
}

- (NSDragOperation)draggingSession:(NSDraggingSession *)session
    sourceOperationMaskForDraggingContext:(NSDraggingContext)context {
    return NSDragOperationCopy;
}

- (void)draggingSession:(NSDraggingSession *)session
               endedAtPoint:(NSPoint)screenPoint
               operation:(NSDragOperation)operation {
    self.dragStarted = NO;
}

@end

@interface DiscoveryRowView : NSView <NSDraggingSource>
@property(nonatomic, copy) NSString *filePath;
@property(nonatomic, copy) NSString *songId;
@property(nonatomic, assign) BOOL dragEnabled;
@property(nonatomic, assign) BOOL hovered;
@property(nonatomic, assign) BOOL dragStarted;
@property(nonatomic, assign) NSPoint mouseDownPoint;
@property(nonatomic, strong) NSTrackingArea *trackingArea;
- (instancetype)initWithItem:(NSDictionary *)item
                       index:(NSInteger)index
                  coverImage:(NSImage *)coverImage
                heartTarget:(id)heartTarget
                heartAction:(SEL)heartAction;
@end

@implementation DiscoveryRowView

- (instancetype)initWithItem:(NSDictionary *)item
                       index:(NSInteger)index
                  coverImage:(NSImage *)coverImage
                heartTarget:(id)heartTarget
                heartAction:(SEL)heartAction {
    self = [super initWithFrame:NSZeroRect];
    if (!self) {
        return nil;
    }
    self.translatesAutoresizingMaskIntoConstraints = NO;
    self.songId = [item[@"song_id"] isKindOfClass:[NSString class]]
        ? item[@"song_id"] : @"";
    NSString *status = [item[@"status"] isKindOfClass:[NSString class]]
        ? item[@"status"] : @"suggested";
    NSString *localPath = [item[@"local_path"] isKindOfClass:[NSString class]]
        ? item[@"local_path"] : @"";
    self.filePath = localPath.length > 0
        && [[NSFileManager defaultManager] fileExistsAtPath:localPath]
        ? localPath : @"";
    self.dragEnabled = self.filePath.length > 0 && [status isEqualToString:@"ready"];

    NSString *artist = [item[@"artist"] isKindOfClass:[NSString class]]
        ? item[@"artist"] : @"";
    NSString *title = [item[@"title"] isKindOfClass:[NSString class]]
        ? item[@"title"] : @"";
    NSString *album = [item[@"album"] isKindOfClass:[NSString class]]
        ? item[@"album"] : @"";
    if (title.length == 0) {
        title = @"未知曲目";
    }
    if (artist.length == 0) {
        artist = @"未知歌手";
    }
    NSString *meta = album.length > 0
        ? [NSString stringWithFormat:@"%@ · %@", artist, album]
        : artist;
    NSString *statusText = @"可下载";
    NSColor *statusColor = AppTextSecondary();
    if ([status isEqualToString:@"downloading"]) {
        statusText = @"下载中…";
        statusColor = AppAccentCyan();
    } else if ([status isEqualToString:@"converting"]) {
        statusText = @"保存中…";
        statusColor = AppAccentCyan();
    } else if ([status isEqualToString:@"ready"]) {
        statusText = @"已保存 · 可拖动";
        statusColor = AppAccentGreen();
    } else if ([status isEqualToString:@"error"]) {
        statusText = @"下载失败";
        statusColor = AppAccentAmber();
    }
    NSInteger durationMs = [item[@"duration_ms"] integerValue];
    NSString *durationText = @"";
    if (durationMs > 0) {
        NSInteger totalSeconds = durationMs / 1000;
        durationText = [NSString stringWithFormat:@"%ld:%02ld",
                        (long)(totalSeconds / 60),
                        (long)(totalSeconds % 60)];
    }
    self.toolTip = self.dragEnabled
        ? @"拖到 Serato Deck"
        : [NSString stringWithFormat:@"点击爱心下载到 %@",
           ConfiguredCrateName()];

    NSImageView *coverView = [[NSImageView alloc] initWithFrame:NSZeroRect];
    coverView.translatesAutoresizingMaskIntoConstraints = NO;
    coverView.wantsLayer = YES;
    coverView.layer.cornerRadius = 5;
    coverView.layer.masksToBounds = YES;
    coverView.layer.backgroundColor = [NSColor colorWithWhite:1.0 alpha:0.07].CGColor;
    if (coverImage) {
        coverView.image = coverImage;
        coverView.imageScaling = NSImageScaleAxesIndependently;
    } else {
        NSImage *placeholder = [NSImage imageWithSystemSymbolName:@"music.note"
                                       accessibilityDescription:nil];
        coverView.image = [placeholder imageWithSymbolConfiguration:
            [NSImageSymbolConfiguration configurationWithPointSize:15 weight:NSFontWeightMedium]];
        coverView.contentTintColor = [NSColor tertiaryLabelColor];
        coverView.imageScaling = NSImageScaleProportionallyUpOrDown;
    }

    NSTextField *titleLabel = MakeLabel(title,
                                        12.0,
                                        NSFontWeightSemibold,
                                        AppTextPrimary());
    titleLabel.alignment = NSTextAlignmentLeft;
    titleLabel.lineBreakMode = NSLineBreakByTruncatingTail;
    [titleLabel setContentCompressionResistancePriority:NSLayoutPriorityDefaultLow
                                         forOrientation:NSLayoutConstraintOrientationHorizontal];
    titleLabel.toolTip = title;
    NSTextField *metaLabel = MakeLabel(meta,
                                      10.0,
                                      NSFontWeightRegular,
                                      AppTextSecondary());
    metaLabel.alignment = NSTextAlignmentLeft;
    metaLabel.lineBreakMode = NSLineBreakByTruncatingTail;
    [metaLabel setContentCompressionResistancePriority:NSLayoutPriorityDefaultLow
                                      forOrientation:NSLayoutConstraintOrientationHorizontal];
    metaLabel.toolTip = meta;
    NSTextField *statusLabel = MakeLabel(statusText,
                                        9.5,
                                        NSFontWeightMedium,
                                        statusColor);
    statusLabel.alignment = NSTextAlignmentLeft;
    statusLabel.lineBreakMode = NSLineBreakByTruncatingTail;
    [statusLabel setContentCompressionResistancePriority:NSLayoutPriorityDefaultLow
                                        forOrientation:NSLayoutConstraintOrientationHorizontal];
    NSStackView *textStack = [NSStackView stackViewWithViews:@[
        titleLabel,
        metaLabel,
        statusLabel,
    ]];
    textStack.translatesAutoresizingMaskIntoConstraints = NO;
    textStack.orientation = NSUserInterfaceLayoutOrientationVertical;
    textStack.alignment = NSLayoutAttributeLeading;
    textStack.spacing = 1;

    NSTextField *durationLabel = MakeLabel(durationText,
                                           10.0,
                                           NSFontWeightMedium,
                                           [NSColor tertiaryLabelColor]);
    durationLabel.alignment = NSTextAlignmentRight;
    [durationLabel setContentHuggingPriority:NSLayoutPriorityRequired
                             forOrientation:NSLayoutConstraintOrientationHorizontal];

    NSImage *heartImage = [NSImage imageWithSystemSymbolName:
        [status isEqualToString:@"ready"] ? @"heart.fill" : @"heart"
                               accessibilityDescription:@"下载"];
    heartImage = [heartImage imageWithSymbolConfiguration:
        [NSImageSymbolConfiguration configurationWithPointSize:15
                                                       weight:NSFontWeightSemibold]];
    NSButton *heartButton = [NSButton buttonWithImage:heartImage
                                               target:heartTarget
                                               action:heartAction];
    heartButton.translatesAutoresizingMaskIntoConstraints = NO;
    heartButton.bordered = NO;
    heartButton.tag = index;
    heartButton.contentTintColor = [status isEqualToString:@"ready"]
        ? [NSColor systemRedColor]
        : [NSColor systemPinkColor];
    heartButton.enabled = !([status isEqualToString:@"downloading"]
                            || [status isEqualToString:@"converting"]
                            || [status isEqualToString:@"ready"]);
    heartButton.toolTip = [status isEqualToString:@"ready"]
        ? @"已下载"
        : [NSString stringWithFormat:@"下载到本地并加入 %@",
           ConfiguredCrateName()];

    NSImageView *dragIcon = [[NSImageView alloc] initWithFrame:NSZeroRect];
    dragIcon.translatesAutoresizingMaskIntoConstraints = NO;
    NSImage *dragImage = [NSImage imageWithSystemSymbolName:@"line.3.horizontal"
                                      accessibilityDescription:@"拖到 Deck"];
    dragIcon.image = [dragImage imageWithSymbolConfiguration:
        [NSImageSymbolConfiguration configurationWithPointSize:10
                                                       weight:NSFontWeightSemibold]];
    dragIcon.contentTintColor = self.dragEnabled
        ? [NSColor secondaryLabelColor]
        : [NSColor quaternaryLabelColor];

    [self addSubview:coverView];
    [self addSubview:textStack];
    [self addSubview:durationLabel];
    [self addSubview:heartButton];
    [self addSubview:dragIcon];
    [NSLayoutConstraint activateConstraints:@[
        [self.heightAnchor constraintEqualToConstant:58],
        [coverView.leadingAnchor constraintEqualToAnchor:self.leadingAnchor constant:7],
        [coverView.centerYAnchor constraintEqualToAnchor:self.centerYAnchor],
        [coverView.widthAnchor constraintEqualToConstant:38],
        [coverView.heightAnchor constraintEqualToConstant:38],
        [textStack.leadingAnchor constraintEqualToAnchor:coverView.trailingAnchor constant:8],
        [textStack.centerYAnchor constraintEqualToAnchor:self.centerYAnchor],
        [textStack.trailingAnchor constraintEqualToAnchor:durationLabel.leadingAnchor constant:-7],
        [titleLabel.widthAnchor constraintEqualToAnchor:textStack.widthAnchor],
        [metaLabel.widthAnchor constraintEqualToAnchor:textStack.widthAnchor],
        [statusLabel.widthAnchor constraintEqualToAnchor:textStack.widthAnchor],
        [durationLabel.centerYAnchor constraintEqualToAnchor:self.centerYAnchor],
        [durationLabel.trailingAnchor constraintEqualToAnchor:heartButton.leadingAnchor constant:-5],
        [heartButton.centerYAnchor constraintEqualToAnchor:self.centerYAnchor],
        [heartButton.widthAnchor constraintEqualToConstant:28],
        [heartButton.heightAnchor constraintEqualToConstant:28],
        [dragIcon.centerYAnchor constraintEqualToAnchor:self.centerYAnchor],
        [dragIcon.leadingAnchor constraintEqualToAnchor:heartButton.trailingAnchor constant:2],
        [dragIcon.trailingAnchor constraintEqualToAnchor:self.trailingAnchor constant:-7],
        [dragIcon.widthAnchor constraintEqualToConstant:12],
        [dragIcon.heightAnchor constraintEqualToConstant:12],
    ]];
    [self setAccessibilityRole:NSAccessibilityButtonRole];
    [self setAccessibilityLabel:[NSString stringWithFormat:@"%@，%@，%@",
                                 title, meta, statusText]];
    [self setAccessibilityHelp:self.toolTip];
    return self;
}

- (void)updateTrackingAreas {
    [super updateTrackingAreas];
    if (self.trackingArea) {
        [self removeTrackingArea:self.trackingArea];
    }
    self.trackingArea = [[NSTrackingArea alloc]
        initWithRect:NSZeroRect
             options:NSTrackingMouseEnteredAndExited
                   | NSTrackingActiveAlways
                   | NSTrackingInVisibleRect
               owner:self
            userInfo:nil];
    [self addTrackingArea:self.trackingArea];
}

- (void)mouseEntered:(NSEvent *)event {
    self.hovered = YES;
    self.needsDisplay = YES;
}

- (void)mouseExited:(NSEvent *)event {
    self.hovered = NO;
    self.needsDisplay = YES;
}

- (void)drawRect:(NSRect)dirtyRect {
    [super drawRect:dirtyRect];
    NSColor *fill = self.hovered
        ? [NSColor colorWithWhite:1.0 alpha:0.075]
        : [NSColor colorWithWhite:1.0 alpha:0.035];
    NSBezierPath *path = [NSBezierPath
        bezierPathWithRoundedRect:NSInsetRect(self.bounds, 0.5, 0.5)
                          xRadius:7
                          yRadius:7];
    [fill setFill];
    [path fill];
    if (self.hovered) {
        [[AppAccentCyan() colorWithAlphaComponent:0.16] setStroke];
        path.lineWidth = 0.8;
        [path stroke];
    }
}

- (BOOL)mouseDownCanMoveWindow {
    return NO;
}

- (BOOL)acceptsFirstMouse:(NSEvent *)event {
    return YES;
}

- (void)mouseDown:(NSEvent *)event {
    self.dragStarted = NO;
    self.mouseDownPoint = [self convertPoint:event.locationInWindow fromView:nil];
}

- (void)mouseDragged:(NSEvent *)event {
    if (!self.dragEnabled || self.dragStarted || self.filePath.length == 0) {
        return;
    }
    NSPoint point = [self convertPoint:event.locationInWindow fromView:nil];
    if (hypot(point.x - self.mouseDownPoint.x, point.y - self.mouseDownPoint.y) < 4.0) {
        return;
    }
    self.dragStarted = YES;
    NSURL *fileURL = [NSURL fileURLWithPath:self.filePath];
    NSPasteboardItem *pasteboardItem = [[NSPasteboardItem alloc] init];
    [pasteboardItem setString:fileURL.absoluteString forType:NSPasteboardTypeFileURL];
    [pasteboardItem setString:fileURL.absoluteString forType:NSPasteboardTypeURL];
    [pasteboardItem setString:self.filePath forType:NSPasteboardTypeString];
    NSData *legacyFileList = [NSPropertyListSerialization
        dataWithPropertyList:@[self.filePath]
                      format:NSPropertyListBinaryFormat_v1_0
                     options:0
                       error:nil];
    if (legacyFileList) {
        [pasteboardItem setData:legacyFileList forType:@"NSFilenamesPboardType"];
    }
    NSDraggingItem *dragItem = [[NSDraggingItem alloc] initWithPasteboardWriter:pasteboardItem];
    NSBitmapImageRep *bitmap = [self bitmapImageRepForCachingDisplayInRect:self.bounds];
    NSImage *snapshot = nil;
    if (bitmap) {
        [self cacheDisplayInRect:self.bounds toBitmapImageRep:bitmap];
        snapshot = [[NSImage alloc] initWithSize:self.bounds.size];
        [snapshot addRepresentation:bitmap];
    }
    [dragItem setDraggingFrame:self.bounds contents:snapshot];
    [self beginDraggingSessionWithItems:@[dragItem] event:event source:self];
}

- (void)mouseUp:(NSEvent *)event {
    if (!self.dragStarted && self.filePath.length > 0) {
        NSPasteboard *pasteboard = [NSPasteboard generalPasteboard];
        [pasteboard clearContents];
        [pasteboard setString:self.filePath forType:NSPasteboardTypeString];
    }
}

- (NSDragOperation)draggingSession:(NSDraggingSession *)session
    sourceOperationMaskForDraggingContext:(NSDraggingContext)context {
    return NSDragOperationCopy;
}

- (void)draggingSession:(NSDraggingSession *)session
               endedAtPoint:(NSPoint)screenPoint
              operation:(NSDragOperation)operation {
    self.dragStarted = NO;
}

@end

@interface FloatingPanelWindow : NSPanel
@property(nonatomic, assign) NSSize lockedFrameSize;
@property(nonatomic, assign) BOOL allowsAnimatedSizeChange;
@end

@implementation FloatingPanelWindow
- (BOOL)canBecomeKeyWindow {
    return YES;
}

- (BOOL)canBecomeMainWindow {
    return NO;
}

- (void)setFrame:(NSRect)frameRect display:(BOOL)flag {
    if (!self.allowsAnimatedSizeChange
        && self.lockedFrameSize.width > 0
        && self.lockedFrameSize.height > 0) {
        if (fabs(frameRect.size.width - self.lockedFrameSize.width) > 0.5
            || fabs(frameRect.size.height - self.lockedFrameSize.height) > 0.5) {
            frameRect.origin = self.frame.origin;
            frameRect.size = self.lockedFrameSize;
        }
    }
    [super setFrame:frameRect display:flag];
}

- (void)setFrame:(NSRect)frameRect display:(BOOL)flag animate:(BOOL)animate {
    if (!self.allowsAnimatedSizeChange
        && self.lockedFrameSize.width > 0
        && self.lockedFrameSize.height > 0) {
        if (fabs(frameRect.size.width - self.lockedFrameSize.width) > 0.5
            || fabs(frameRect.size.height - self.lockedFrameSize.height) > 0.5) {
            frameRect.origin = self.frame.origin;
            frameRect.size = self.lockedFrameSize;
        }
    }
    [super setFrame:frameRect display:flag animate:animate];
}

- (void)zoom:(id)sender {
    if (self.allowsAnimatedSizeChange) {
        return;
    }
    NSRect frame = self.frame;
    if (self.lockedFrameSize.width > 0 && self.lockedFrameSize.height > 0) {
        frame.size = self.lockedFrameSize;
        [self setFrame:frame display:YES];
    }
}
@end

@interface FloatingLauncherView : NSButton
@property(nonatomic, strong) NSImage *iconImage;
@property(nonatomic, strong) NSColor *statusColor;
@property(nonatomic, assign) BOOL hovered;
@property(nonatomic, assign) BOOL draggingWindow;
@property(nonatomic, assign) NSPoint initialMouseLocation;
@property(nonatomic, assign) NSPoint initialWindowOrigin;
@property(nonatomic, strong) NSTrackingArea *trackingArea;
- (instancetype)initWithTarget:(id)target action:(SEL)action;
@end

@implementation FloatingLauncherView

- (instancetype)initWithTarget:(id)target action:(SEL)action {
    self = [super initWithFrame:NSZeroRect];
    if (!self) {
        return nil;
    }
    self.translatesAutoresizingMaskIntoConstraints = NO;
    self.bordered = NO;
    self.title = @"";
    self.image = nil;
    self.focusRingType = NSFocusRingTypeNone;
    self.target = target;
    self.action = action;
    self.wantsLayer = YES;
    self.iconImage = CrateFlowHeadImage();
    self.toolTip = @"点击展开或收起 CrateFlow；拖动移动；悬停晃一下";
    [self setAccessibilityLabel:@"CrateFlow 悬浮图标"];
    [self setAccessibilityHelp:@"点击展开完整面板，拖动可移动图标"];
    return self;
}

- (BOOL)isOpaque {
    return NO;
}

- (BOOL)acceptsFirstMouse:(NSEvent *)event {
    return YES;
}

- (BOOL)mouseDownCanMoveWindow {
    return NO;
}

- (void)setStatusColor:(NSColor *)statusColor {
    _statusColor = [statusColor copy];
    self.needsDisplay = YES;
}

- (void)updateTrackingAreas {
    [super updateTrackingAreas];
    if (self.trackingArea) {
        [self removeTrackingArea:self.trackingArea];
    }
    self.trackingArea = [[NSTrackingArea alloc]
        initWithRect:NSZeroRect
             options:NSTrackingMouseEnteredAndExited
                   | NSTrackingActiveAlways
                   | NSTrackingInVisibleRect
               owner:self
            userInfo:nil];
    [self addTrackingArea:self.trackingArea];
}

- (void)resetCursorRects {
    [super resetCursorRects];
    [self addCursorRect:self.bounds cursor:NSCursor.pointingHandCursor];
}

- (void)mouseEntered:(NSEvent *)event {
    self.hovered = YES;
    self.needsDisplay = YES;
    [self playHeadSway];
}

- (void)mouseExited:(NSEvent *)event {
    self.hovered = NO;
    self.needsDisplay = YES;
}

- (void)drawRect:(NSRect)dirtyRect {
    NSImage *icon = self.iconImage ?: CrateFlowHeadImage();
    NSRect iconRect = NSInsetRect(self.bounds, 1.5, 1.5);
    [icon drawInRect:iconRect
            fromRect:NSZeroRect
           operation:NSCompositingOperationSourceOver
            fraction:1.0
      respectFlipped:YES
               hints:nil];
}

- (void)playHeadSway {
    if (self.draggingWindow
        || [NSWorkspace sharedWorkspace].accessibilityDisplayShouldReduceMotion
        || !self.layer) {
        return;
    }
    [self.layer removeAnimationForKey:@"crateflow.headSway"];
    CAKeyframeAnimation *sway =
        [CAKeyframeAnimation animationWithKeyPath:@"transform.rotation.z"];
    sway.values = @[@0.0, @0.055, @-0.04, @0.02, @0.0];
    sway.keyTimes = @[@0.0, @0.22, @0.52, @0.78, @1.0];
    sway.duration = 0.48;
    sway.timingFunction =
        [CAMediaTimingFunction functionWithName:kCAMediaTimingFunctionEaseOut];
    sway.fillMode = kCAFillModeForwards;
    sway.removedOnCompletion = YES;
    [self.layer addAnimation:sway forKey:@"crateflow.headSway"];
}

- (void)mouseDown:(NSEvent *)event {
    [self.layer removeAnimationForKey:@"crateflow.headSway"];
    self.layer.transform = CATransform3DIdentity;
    self.draggingWindow = NO;
    self.initialMouseLocation = [NSEvent mouseLocation];
    self.initialWindowOrigin = self.window.frame.origin;
}

- (void)mouseDragged:(NSEvent *)event {
    NSPoint current = [NSEvent mouseLocation];
    CGFloat dx = current.x - self.initialMouseLocation.x;
    CGFloat dy = current.y - self.initialMouseLocation.y;
    if (!self.draggingWindow && hypot(dx, dy) < 3.0) {
        return;
    }
    if (!self.draggingWindow) {
        [self.layer removeAnimationForKey:@"crateflow.headSway"];
        self.layer.transform = CATransform3DIdentity;
    }
    self.draggingWindow = YES;
    [self.window setFrameOrigin:NSMakePoint(self.initialWindowOrigin.x + dx,
                                            self.initialWindowOrigin.y + dy)];
}

- (void)mouseUp:(NSEvent *)event {
    if (self.draggingWindow) {
        self.draggingWindow = NO;
        return;
    }
    if (self.target && self.action
        && [self.target respondsToSelector:self.action]) {
        [NSApp sendAction:self.action to:self.target from:self];
    }
}

- (void)rightMouseDown:(NSEvent *)event {
    NSMenu *menu = [[NSMenu alloc] initWithTitle:@""];
    NSMenuItem *expand = [[NSMenuItem alloc]
        initWithTitle:@"展开完整面板"
               action:@selector(toggleExpanded:)
        keyEquivalent:@""];
    expand.target = self.target;
    [menu addItem:expand];
    [menu addItem:[NSMenuItem separatorItem]];
    NSMenuItem *quit = [[NSMenuItem alloc]
        initWithTitle:@"退出 CrateFlow"
               action:@selector(terminateApp:)
        keyEquivalent:@""];
    quit.target = self.target;
    [menu addItem:quit];
    [NSMenu popUpContextMenu:menu withEvent:event forView:self];
}

- (BOOL)accessibilityPerformPress {
    if (self.target && self.action
        && [self.target respondsToSelector:self.action]) {
        [NSApp sendAction:self.action to:self.target from:self];
        return YES;
    }
    return NO;
}

@end

@interface WindowDragHandleView : NSView
@property(nonatomic, assign) BOOL hovered;
@property(nonatomic, strong) NSTrackingArea *trackingArea;
@end

@implementation WindowDragHandleView

- (instancetype)initWithFrame:(NSRect)frameRect {
    self = [super initWithFrame:frameRect];
    if (!self) {
        return nil;
    }
    self.translatesAutoresizingMaskIntoConstraints = NO;
    self.toolTip = @"拖动移动窗口";
    [self setAccessibilityRole:NSAccessibilityButtonRole];
    [self setAccessibilityLabel:@"移动窗口"];
    NSImageView *imageView = [[NSImageView alloc] initWithFrame:NSZeroRect];
    imageView.translatesAutoresizingMaskIntoConstraints = NO;
    NSImage *image = [NSImage imageWithSystemSymbolName:@"line.3.horizontal"
                                  accessibilityDescription:@"拖动移动窗口"];
    imageView.image = [image imageWithSymbolConfiguration:
        [NSImageSymbolConfiguration configurationWithPointSize:11 weight:NSFontWeightSemibold]];
    imageView.contentTintColor = [NSColor tertiaryLabelColor];
    [self addSubview:imageView];
    [NSLayoutConstraint activateConstraints:@[
        [imageView.centerXAnchor constraintEqualToAnchor:self.centerXAnchor],
        [imageView.centerYAnchor constraintEqualToAnchor:self.centerYAnchor],
        [imageView.widthAnchor constraintEqualToConstant:16],
        [imageView.heightAnchor constraintEqualToConstant:16],
    ]];
    return self;
}

- (BOOL)acceptsFirstMouse:(NSEvent *)event {
    return YES;
}

- (BOOL)mouseDownCanMoveWindow {
    return NO;
}

- (void)updateTrackingAreas {
    [super updateTrackingAreas];
    if (self.trackingArea) {
        [self removeTrackingArea:self.trackingArea];
    }
    self.trackingArea = [[NSTrackingArea alloc]
        initWithRect:NSZeroRect
             options:NSTrackingMouseEnteredAndExited
                   | NSTrackingActiveAlways
                   | NSTrackingInVisibleRect
               owner:self
            userInfo:nil];
    [self addTrackingArea:self.trackingArea];
}

- (void)resetCursorRects {
    [super resetCursorRects];
    [self addCursorRect:self.bounds cursor:NSCursor.openHandCursor];
}

- (void)mouseEntered:(NSEvent *)event {
    self.hovered = YES;
    self.needsDisplay = YES;
}

- (void)mouseExited:(NSEvent *)event {
    self.hovered = NO;
    self.needsDisplay = YES;
}

- (void)drawRect:(NSRect)dirtyRect {
    [super drawRect:dirtyRect];
}

- (void)mouseDown:(NSEvent *)event {
    [self.window performWindowDragWithEvent:event];
}

@end

@interface CrateFlowSettingsWindowController : NSWindowController <NSWindowDelegate>
@property(nonatomic, strong) NSTextField *seratoField;
@property(nonatomic, strong) NSTextField *seratoDetectionLabel;
@property(nonatomic, strong) NSTextField *neteaseField;
@property(nonatomic, strong) NSTextField *outputField;
@property(nonatomic, strong) NSTextField *crateField;
@property(nonatomic, strong) NSButton *discoveryCheckbox;
@property(nonatomic, copy) void (^onSaved)(void);
@property(nonatomic, weak) NSWindow *hostWindow;
@property(nonatomic, strong) NSRunningApplication *previousApplication;
- (instancetype)initWithCompletion:(void (^)(void))completion;
- (void)showSettings;
- (void)refreshSeratoDetectionStatusForAppPath:(NSString *)appPath;
@end

@implementation CrateFlowSettingsWindowController

- (instancetype)initWithCompletion:(void (^)(void))completion {
    NSRect frame = NSMakeRect(0, 0, 620, 462);
    NSWindow *window = [[NSWindow alloc]
        initWithContentRect:frame
                  styleMask:(NSWindowStyleMaskTitled
                             | NSWindowStyleMaskClosable
                             | NSWindowStyleMaskMiniaturizable)
                    backing:NSBackingStoreBuffered
                      defer:NO];
    window.title = @"CrateFlow 设置";
    window.releasedWhenClosed = NO;
    window.delegate = self;
    window.appearance = [NSAppearance appearanceNamed:NSAppearanceNameDarkAqua];
    window.level = NSFloatingWindowLevel;
    self = [super initWithWindow:window];
    if (!self) {
        return nil;
    }
    self.onSaved = completion;
    [self buildContent];
    [self loadConfiguration];
    return self;
}

- (NSTextField *)pathField {
    NSTextField *field = [[NSTextField alloc] initWithFrame:NSZeroRect];
    field.translatesAutoresizingMaskIntoConstraints = NO;
    field.font = [NSFont systemFontOfSize:12];
    field.lineBreakMode = NSLineBreakByTruncatingMiddle;
    [field.widthAnchor constraintEqualToConstant:330].active = YES;
    return field;
}

- (NSButton *)smallButtonWithTitle:(NSString *)title action:(SEL)action {
    NSButton *button = [NSButton buttonWithTitle:title target:self action:action];
    button.translatesAutoresizingMaskIntoConstraints = NO;
    button.bezelStyle = NSBezelStyleRounded;
    button.controlSize = NSControlSizeSmall;
    button.font = [NSFont systemFontOfSize:11 weight:NSFontWeightMedium];
    return button;
}

- (NSStackView *)rowWithTitle:(NSString *)title view:(NSView *)view {
    NSTextField *label = [NSTextField labelWithString:title];
    label.translatesAutoresizingMaskIntoConstraints = NO;
    label.font = [NSFont systemFontOfSize:12 weight:NSFontWeightMedium];
    label.textColor = [NSColor labelColor];
    [label.widthAnchor constraintEqualToConstant:132].active = YES;
    NSStackView *row = [NSStackView stackViewWithViews:@[label, view]];
    row.orientation = NSUserInterfaceLayoutOrientationHorizontal;
    row.alignment = NSLayoutAttributeCenterY;
    row.spacing = 10;
    return row;
}

- (void)buildContent {
    NSView *content = self.window.contentView;
    NSStackView *stack = [[NSStackView alloc] initWithFrame:NSZeroRect];
    stack.translatesAutoresizingMaskIntoConstraints = NO;
    stack.orientation = NSUserInterfaceLayoutOrientationVertical;
    stack.alignment = NSLayoutAttributeLeading;
    stack.spacing = 12;
    [content addSubview:stack];
    [NSLayoutConstraint activateConstraints:@[
        [stack.leadingAnchor constraintEqualToAnchor:content.leadingAnchor constant:24],
        [stack.trailingAnchor constraintEqualToAnchor:content.trailingAnchor constant:-24],
        [stack.topAnchor constraintEqualToAnchor:content.topAnchor constant:22],
        [stack.bottomAnchor constraintLessThanOrEqualToAnchor:content.bottomAnchor constant:-20],
    ]];

    NSTextField *title = [NSTextField labelWithString:@"CrateFlow 设置"];
    title.font = [NSFont systemFontOfSize:18 weight:NSFontWeightSemibold];
    NSTextField *intro = [NSTextField labelWithString:
        @"Serato 会自动检测，确认歌曲目录与 Crate 名称后即可开始工作。路径只保存在这台 Mac 上；"
        @"自动点击 Serato 界面需要简体中文 Serato DJ Pro。"];
    intro.font = [NSFont systemFontOfSize:11.5];
    intro.textColor = [NSColor secondaryLabelColor];
    intro.maximumNumberOfLines = 2;
    intro.lineBreakMode = NSLineBreakByWordWrapping;
    intro.preferredMaxLayoutWidth = 548;
    [stack addArrangedSubview:title];
    [stack addArrangedSubview:intro];

    self.seratoField = [self pathField];
    NSButton *seratoChoose = [self smallButtonWithTitle:@"选择…" action:@selector(chooseSeratoApp:)];
    NSStackView *seratoControl = [NSStackView stackViewWithViews:@[self.seratoField, seratoChoose]];
    seratoControl.spacing = 7;
    [stack addArrangedSubview:[self rowWithTitle:@"Serato 安装位置" view:seratoControl]];

    self.seratoDetectionLabel = [NSTextField labelWithString:@""];
    self.seratoDetectionLabel.font = [NSFont systemFontOfSize:10.5];
    self.seratoDetectionLabel.textColor = [NSColor tertiaryLabelColor];
    self.seratoDetectionLabel.maximumNumberOfLines = 2;
    self.seratoDetectionLabel.lineBreakMode = NSLineBreakByTruncatingMiddle;
    self.seratoDetectionLabel.preferredMaxLayoutWidth = 540;
    [stack addArrangedSubview:self.seratoDetectionLabel];

    self.neteaseField = [self pathField];
    NSButton *neteaseChoose = [self smallButtonWithTitle:@"选择…" action:@selector(chooseNeteaseDirectory:)];
    NSStackView *neteaseControl = [NSStackView stackViewWithViews:@[self.neteaseField, neteaseChoose]];
    neteaseControl.spacing = 7;
    [stack addArrangedSubview:[self rowWithTitle:@"网易云下载目录" view:neteaseControl]];

    self.outputField = [self pathField];
    NSButton *outputChoose = [self smallButtonWithTitle:@"选择…" action:@selector(chooseOutputDirectory:)];
    NSStackView *outputControl = [NSStackView stackViewWithViews:@[self.outputField, outputChoose]];
    outputControl.spacing = 7;
    [stack addArrangedSubview:[self rowWithTitle:@"转换后歌曲保存目录" view:outputControl]];

    self.crateField = [[NSTextField alloc] initWithFrame:NSZeroRect];
    self.crateField.translatesAutoresizingMaskIntoConstraints = NO;
    self.crateField.font = [NSFont systemFontOfSize:12];
    [self.crateField.widthAnchor constraintEqualToConstant:330].active = YES;
    [stack addArrangedSubview:[self rowWithTitle:@"新歌存放 Crate 名称" view:self.crateField]];

    NSTextField *crateNote = [NSTextField labelWithString:
        @"请先在 Serato 侧边栏创建同名 Crate；Serato 已打开时只向现有 Crate 导入。"];
    crateNote.font = [NSFont systemFontOfSize:10.5];
    crateNote.textColor = [NSColor tertiaryLabelColor];
    [stack addArrangedSubview:crateNote];

    self.discoveryCheckbox = [NSButton checkboxWithTitle:@"启用网易云新歌推荐与下载"
                                                  target:nil
                                                  action:nil];
    self.discoveryCheckbox.controlSize = NSControlSizeSmall;
    self.discoveryCheckbox.font = [NSFont systemFontOfSize:12 weight:NSFontWeightMedium];
    [stack addArrangedSubview:self.discoveryCheckbox];

    NSTextField *discoveryNote = [NSTextField labelWithString:
        @"默认关闭。启用后会向 music.163.com 发送当前歌曲信息，并可能下载歌曲文件；"
        @"请只下载你有权使用的内容，应用不绕过会员或版权限制。"];
    discoveryNote.font = [NSFont systemFontOfSize:10.5];
    discoveryNote.textColor = [NSColor tertiaryLabelColor];
    discoveryNote.maximumNumberOfLines = 3;
    discoveryNote.lineBreakMode = NSLineBreakByWordWrapping;
    discoveryNote.preferredMaxLayoutWidth = 540;
    [stack addArrangedSubview:discoveryNote];

    NSStackView *spacer = [NSStackView stackViewWithViews:@[]];
    spacer.orientation = NSUserInterfaceLayoutOrientationHorizontal;
    [spacer setContentHuggingPriority:NSLayoutPriorityDefaultLow
                      forOrientation:NSLayoutConstraintOrientationHorizontal];
    NSButton *cancel = [self smallButtonWithTitle:@"取消" action:@selector(cancelSettings:)];
    NSButton *save = [self smallButtonWithTitle:@"保存并继续" action:@selector(saveSettings:)];
    [save.widthAnchor constraintEqualToConstant:108].active = YES;
    save.keyEquivalent = @"\r";
    cancel.keyEquivalent = @"\x1b";
    NSStackView *buttons = [NSStackView stackViewWithViews:@[spacer, cancel, save]];
    buttons.orientation = NSUserInterfaceLayoutOrientationHorizontal;
    buttons.spacing = 8;
    [buttons.widthAnchor constraintEqualToConstant:548].active = YES;
    [stack addArrangedSubview:buttons];
}

- (void)loadConfiguration {
    self.seratoField.stringValue = ConfiguredSeratoAppPath();
    self.neteaseField.stringValue = ConfiguredNeteaseDownloadDir();
    self.outputField.stringValue = ConfiguredOutputDir();
    self.crateField.stringValue = ConfiguredCrateName();
    self.discoveryCheckbox.state = ConfiguredDiscoveryEnabled()
        ? NSControlStateValueOn : NSControlStateValueOff;
    [self refreshSeratoDetectionStatus];
}

- (void)refreshSeratoDetectionStatus {
    [self refreshSeratoDetectionStatusForAppPath:ConfiguredSeratoAppPath()];
}

- (void)refreshSeratoDetectionStatusForAppPath:(NSString *)appPath {
    NSFileManager *fm = [NSFileManager defaultManager];
    NSString *databasePath = V2SeratoLibraryDatabasePath();
    BOOL appFound = [fm fileExistsAtPath:appPath];
    BOOL libraryFound = [fm fileExistsAtPath:databasePath];
    NSString *shortDatabasePath = [databasePath stringByAbbreviatingWithTildeInPath];

    if (appFound && libraryFound) {
        self.seratoDetectionLabel.stringValue = [NSString stringWithFormat:
            @"已自动检测到 Serato 和曲库：%@", shortDatabasePath];
        self.seratoDetectionLabel.textColor = AppAccentGreen();
    } else if (appFound) {
        self.seratoDetectionLabel.stringValue =
            @"已检测到 Serato App；尚未发现曲库，请先打开一次 Serato 完成曲库初始化。";
        self.seratoDetectionLabel.textColor = AppAccentAmber();
    } else if (libraryFound) {
        self.seratoDetectionLabel.stringValue =
            @"已检测到 Serato 曲库；未找到 Serato App，请手动选择安装位置。";
        self.seratoDetectionLabel.textColor = AppAccentAmber();
    } else {
        self.seratoDetectionLabel.stringValue =
            @"未自动检测到 Serato。安装后可手动选择 App；曲库会自动继续查找。";
        self.seratoDetectionLabel.textColor = [NSColor tertiaryLabelColor];
    }
    self.seratoDetectionLabel.toolTip = [NSString stringWithFormat:
        @"Serato App：%@\n曲库数据库：%@", appPath, databasePath];
}

- (void)showSettings {
    NSRunningApplication *frontmost = NSWorkspace.sharedWorkspace.frontmostApplication;
    if (frontmost && ![frontmost.bundleIdentifier isEqualToString:NSBundle.mainBundle.bundleIdentifier]) {
        self.previousApplication = frontmost;
    }
    [self loadConfiguration];
    [self.window center];
    [self showWindow:nil];
    [self.window makeKeyAndOrderFront:nil];
    [NSApp activateIgnoringOtherApps:YES];
}

- (void)chooseSeratoApp:(id)sender {
    NSOpenPanel *panel = [NSOpenPanel openPanel];
    panel.canChooseFiles = YES;
    panel.canChooseDirectories = NO;
    panel.allowsMultipleSelection = NO;
    panel.treatsFilePackagesAsDirectories = NO;
    panel.allowedContentTypes = @[UTTypeApplicationBundle];
    panel.prompt = @"选择 Serato";
    if ([panel runModal] == NSModalResponseOK) {
        self.seratoField.stringValue = panel.URL.path;
        [self refreshSeratoDetectionStatusForAppPath:panel.URL.path];
    }
}

- (void)chooseNeteaseDirectory:(id)sender {
    NSOpenPanel *panel = [NSOpenPanel openPanel];
    panel.canChooseFiles = NO;
    panel.canChooseDirectories = YES;
    panel.canCreateDirectories = YES;
    panel.allowsMultipleSelection = NO;
    panel.prompt = @"选择目录";
    if ([panel runModal] == NSModalResponseOK) {
        self.neteaseField.stringValue = panel.URL.path;
    }
}

- (void)chooseOutputDirectory:(id)sender {
    NSOpenPanel *panel = [NSOpenPanel openPanel];
    panel.canChooseFiles = NO;
    panel.canChooseDirectories = YES;
    panel.canCreateDirectories = YES;
    panel.allowsMultipleSelection = NO;
    panel.prompt = @"选择目录";
    if ([panel runModal] == NSModalResponseOK) {
        self.outputField.stringValue = panel.URL.path;
    }
}

- (void)cancelSettings:(id)sender {
    [self.window close];
}

- (void)windowWillClose:(NSNotification *)notification {
    NSRunningApplication *previous = self.previousApplication;
    self.previousApplication = nil;
    if (previous && !previous.terminated) {
        [previous activateWithOptions:0];
    } else if (self.hostWindow.isVisible) {
        [self.hostWindow orderFrontRegardless];
    }
}

- (void)saveSettings:(id)sender {
    NSString *serato = [self.seratoField.stringValue
        stringByExpandingTildeInPath];
    NSString *netease = [self.neteaseField.stringValue
        stringByExpandingTildeInPath];
    NSString *output = [self.outputField.stringValue
        stringByExpandingTildeInPath];
    NSString *crate = [self.crateField.stringValue
        stringByTrimmingCharactersInSet:[NSCharacterSet whitespaceAndNewlineCharacterSet]];

    if (serato.length == 0 || netease.length == 0 || output.length == 0 || crate.length == 0) {
        [self showValidationAlert:@"请填写所有必填项。"];
        return;
    }
    NSFileManager *fm = [NSFileManager defaultManager];
    if (![fm fileExistsAtPath:serato]) {
        [self showValidationAlert:@"没有找到 Serato App，请检查“Serato 安装位置”。"];
        return;
    }
    NSError *error = nil;
    if (![fm fileExistsAtPath:netease]) {
        if (![fm createDirectoryAtPath:netease
           withIntermediateDirectories:YES
                            attributes:nil
                                 error:&error]) {
            [self showValidationAlert:[NSString stringWithFormat:
                @"无法创建网易云下载目录：%@", error.localizedDescription ?: @""]];
            return;
        }
    }
    if (![fm fileExistsAtPath:output]) {
        if (![fm createDirectoryAtPath:output
           withIntermediateDirectories:YES
                            attributes:nil
                                 error:&error]) {
            [self showValidationAlert:[NSString stringWithFormat:
                @"无法创建转换输出目录：%@", error.localizedDescription ?: @""]];
            return;
        }
    }

    NSMutableDictionary *config = [AppConfigDictionary() mutableCopy]
        ?: [NSMutableDictionary dictionary];
    config[@"serato_app_path"] = serato;
    config[@"netease_download_dir"] = netease;
    config[@"output_dir"] = output;
    config[@"serato_crate_name"] = crate;
    config[@"netease_discovery_enabled"] = self.discoveryCheckbox.state == NSControlStateValueOn
        ? @YES : @NO;
    config[@"updated_at"] = @([[NSDate date] timeIntervalSince1970]);

    [fm createDirectoryAtPath:AppConfigDirectory()
  withIntermediateDirectories:YES
                   attributes:nil
                        error:nil];
    NSData *data = [NSJSONSerialization dataWithJSONObject:config
                                                   options:NSJSONWritingPrettyPrinted
                                                     error:&error];
    if (!data || ![data writeToFile:AppConfigFilePath()
                           options:NSDataWritingAtomic
                             error:&error]) {
        [self showValidationAlert:[NSString stringWithFormat:
            @"无法保存设置：%@", error.localizedDescription ?: @""]];
        return;
    }
    setenv("CRATEFLOW_SERATO_APP_PATH", serato.UTF8String, 1);
    setenv("CRATEFLOW_SERATO_CRATE_NAME", crate.UTF8String, 1);
    [self.window close];
    if (self.onSaved) {
        self.onSaved();
    }
}

- (void)showValidationAlert:(NSString *)message {
    NSAlert *alert = [[NSAlert alloc] init];
    alert.alertStyle = NSAlertStyleWarning;
    alert.messageText = @"设置未保存";
    alert.informativeText = message ?: @"";
    [alert addButtonWithTitle:@"好"];
    [alert runModal];
}

@end

@interface CrateFlowPermissionsWindowController : NSWindowController <NSWindowDelegate>
@property(nonatomic, strong) NSTextField *accessibilityStatus;
@property(nonatomic, strong) NSTextField *screenStatus;
@property(nonatomic, strong) NSTextField *summaryLabel;
@property(nonatomic, strong) NSTimer *pollTimer;
@property(nonatomic, assign) BOOL completed;
@property(nonatomic, copy) void (^onReady)(void);
@property(nonatomic, strong) NSRunningApplication *previousApplication;
- (instancetype)initWithCompletion:(void (^)(void))completion;
- (void)showPermissions;
@end

@implementation CrateFlowPermissionsWindowController

- (instancetype)initWithCompletion:(void (^)(void))completion {
    NSRect frame = NSMakeRect(0, 0, 540, 318);
    NSWindow *window = [[NSWindow alloc]
        initWithContentRect:frame
                  styleMask:(NSWindowStyleMaskTitled
                             | NSWindowStyleMaskClosable
                             | NSWindowStyleMaskMiniaturizable)
                    backing:NSBackingStoreBuffered
                      defer:NO];
    window.title = @"CrateFlow 权限检查";
    window.releasedWhenClosed = NO;
    window.delegate = self;
    window.appearance = [NSAppearance appearanceNamed:NSAppearanceNameDarkAqua];
    window.level = NSFloatingWindowLevel;
    self = [super initWithWindow:window];
    if (!self) {
        return nil;
    }
    self.onReady = completion;
    [self buildContent];
    return self;
}

- (NSTextField *)statusLabel {
    NSTextField *label = [NSTextField labelWithString:@"检查中…"];
    label.font = [NSFont systemFontOfSize:12 weight:NSFontWeightSemibold];
    label.textColor = [NSColor systemOrangeColor];
    return label;
}

- (void)buildContent {
    NSView *content = self.window.contentView;
    NSStackView *stack = [[NSStackView alloc] initWithFrame:NSZeroRect];
    stack.translatesAutoresizingMaskIntoConstraints = NO;
    stack.orientation = NSUserInterfaceLayoutOrientationVertical;
    stack.alignment = NSLayoutAttributeLeading;
    stack.spacing = 12;
    [content addSubview:stack];
    [NSLayoutConstraint activateConstraints:@[
        [stack.leadingAnchor constraintEqualToAnchor:content.leadingAnchor constant:24],
        [stack.trailingAnchor constraintEqualToAnchor:content.trailingAnchor constant:-24],
        [stack.topAnchor constraintEqualToAnchor:content.topAnchor constant:22],
    ]];

    NSTextField *title = [NSTextField labelWithString:@"首次使用需要两项权限"];
    title.font = [NSFont systemFontOfSize:18 weight:NSFontWeightSemibold];
    NSTextField *intro = [NSTextField labelWithString:
        @"只有让 CrateFlow 自动操作 Serato 时才需要权限。两项都授权后会自动继续。"];
    intro.font = [NSFont systemFontOfSize:11.5];
    intro.textColor = [NSColor secondaryLabelColor];
    intro.maximumNumberOfLines = 2;
    intro.lineBreakMode = NSLineBreakByWordWrapping;
    intro.preferredMaxLayoutWidth = 490;
    [stack addArrangedSubview:title];
    [stack addArrangedSubview:intro];

    self.accessibilityStatus = [self statusLabel];
    NSButton *accessibilityOpen = [NSButton buttonWithTitle:@"打开辅助功能设置"
                                                       target:self
                                                       action:@selector(openAccessibilitySettings:)];
    accessibilityOpen.controlSize = NSControlSizeSmall;
    NSStackView *accessibilityRow = [NSStackView stackViewWithViews:@[
        self.accessibilityStatus,
        FlexibleSpacer(),
        accessibilityOpen,
    ]];
    accessibilityRow.orientation = NSUserInterfaceLayoutOrientationHorizontal;
    accessibilityRow.spacing = 10;
    [accessibilityRow.widthAnchor constraintEqualToConstant:490].active = YES;
    [stack addArrangedSubview:accessibilityRow];

    self.screenStatus = [self statusLabel];
    NSButton *screenOpen = [NSButton buttonWithTitle:@"打开屏幕录制设置"
                                                target:self
                                                action:@selector(openScreenRecordingSettings:)];
    screenOpen.controlSize = NSControlSizeSmall;
    NSStackView *screenRow = [NSStackView stackViewWithViews:@[
        self.screenStatus,
        FlexibleSpacer(),
        screenOpen,
    ]];
    screenRow.orientation = NSUserInterfaceLayoutOrientationHorizontal;
    screenRow.spacing = 10;
    [screenRow.widthAnchor constraintEqualToConstant:490].active = YES;
    [stack addArrangedSubview:screenRow];

    self.summaryLabel = [NSTextField labelWithString:
        @"授权后如果系统提示，请重新打开 CrateFlow。"];
    self.summaryLabel.font = [NSFont systemFontOfSize:11];
    self.summaryLabel.textColor = [NSColor tertiaryLabelColor];
    self.summaryLabel.maximumNumberOfLines = 3;
    self.summaryLabel.lineBreakMode = NSLineBreakByWordWrapping;
    self.summaryLabel.preferredMaxLayoutWidth = 490;
    [stack addArrangedSubview:self.summaryLabel];

    NSButton *recheck = [NSButton buttonWithTitle:@"重新检查"
                                             target:self
                                             action:@selector(recheckPermissions:)];
    recheck.controlSize = NSControlSizeSmall;
    [stack addArrangedSubview:recheck];
}

- (void)showPermissions {
    NSRunningApplication *frontmost = NSWorkspace.sharedWorkspace.frontmostApplication;
    if (frontmost && ![frontmost.bundleIdentifier isEqualToString:NSBundle.mainBundle.bundleIdentifier]) {
        self.previousApplication = frontmost;
    }
    if (![SeratoUIAutomation hasAccessibilityPermission]) {
        [SeratoUIAutomation requestAccessibilityPermission];
    }
    if (![SeratoUIAutomation hasScreenCapturePermission]) {
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(0.5 * NSEC_PER_SEC)),
                       dispatch_get_main_queue(), ^{
            if (![SeratoUIAutomation hasScreenCapturePermission]) {
                [SeratoUIAutomation requestScreenCapturePermission];
            }
        });
    }
    [self.window center];
    [self showWindow:nil];
    [self.window makeKeyAndOrderFront:nil];
    [NSApp activateIgnoringOtherApps:YES];
    [self refreshStatus:nil];
    if (self.pollTimer) {
        [self.pollTimer invalidate];
    }
    self.pollTimer = [NSTimer scheduledTimerWithTimeInterval:0.8
                                                      target:self
                                                    selector:@selector(refreshStatus:)
                                                    userInfo:nil
                                                     repeats:YES];
}

- (void)refreshStatus:(id)sender {
    BOOL accessibility = [SeratoUIAutomation hasAccessibilityPermission];
    BOOL screen = [SeratoUIAutomation hasScreenCapturePermission];
    self.accessibilityStatus.stringValue = accessibility ? @"辅助功能：已授权" : @"辅助功能：未授权";
    self.accessibilityStatus.textColor = accessibility
        ? [NSColor systemGreenColor] : [NSColor systemOrangeColor];
    self.screenStatus.stringValue = screen ? @"屏幕录制：已授权" : @"屏幕录制：未授权";
    self.screenStatus.textColor = screen
        ? [NSColor systemGreenColor] : [NSColor systemOrangeColor];
    if (accessibility && screen) {
        self.summaryLabel.stringValue = @"两项权限都已完成，正在继续启动。";
        self.summaryLabel.textColor = [NSColor systemGreenColor];
        if (!self.completed) {
            self.completed = YES;
            [self.pollTimer invalidate];
            self.pollTimer = nil;
            dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(0.45 * NSEC_PER_SEC)),
                           dispatch_get_main_queue(), ^{
                [self.window close];
                if (self.onReady) {
                    self.onReady();
                }
            });
        }
    } else {
        self.summaryLabel.stringValue = @"请在系统设置中勾选 CrateFlow；如果系统要求，请重新打开应用。";
        self.summaryLabel.textColor = [NSColor tertiaryLabelColor];
    }
}

- (void)recheckPermissions:(id)sender {
    [self refreshStatus:sender];
}

- (void)openAccessibilitySettings:(id)sender {
    NSURL *url = [NSURL URLWithString:
        @"x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility"];
    [[NSWorkspace sharedWorkspace] openURL:url];
}

- (void)openScreenRecordingSettings:(id)sender {
    NSURL *url = [NSURL URLWithString:
        @"x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture"];
    [[NSWorkspace sharedWorkspace] openURL:url];
}

- (void)windowWillClose:(NSNotification *)notification {
    [self.pollTimer invalidate];
    self.pollTimer = nil;
    NSRunningApplication *previous = self.previousApplication;
    self.previousApplication = nil;
    if (previous && !previous.terminated) {
        [previous activateWithOptions:0];
    }
}

@end

@interface CrateFlowHelpWindowController : NSWindowController <NSWindowDelegate>
@property(nonatomic, strong) NSTextView *textView;
@property(nonatomic, weak) NSWindow *hostWindow;
@property(nonatomic, strong) NSRunningApplication *previousApplication;
- (instancetype)initWithHelpText:(NSString *)helpText;
- (void)showHelp;
@end

@implementation CrateFlowHelpWindowController

- (instancetype)initWithHelpText:(NSString *)helpText {
    NSRect frame = NSMakeRect(0, 0, 500, 540);
    NSWindow *window = [[NSWindow alloc]
        initWithContentRect:frame
                  styleMask:(NSWindowStyleMaskTitled | NSWindowStyleMaskClosable)
                    backing:NSBackingStoreBuffered
                      defer:NO];
    window.title = @"CrateFlow 使用说明";
    window.releasedWhenClosed = NO;
    window.delegate = self;
    window.appearance = [NSAppearance appearanceNamed:NSAppearanceNameDarkAqua];
    window.level = NSFloatingWindowLevel;
    self = [super initWithWindow:window];
    if (!self) {
        return nil;
    }
    [self buildContentWithHelpText:helpText];
    return self;
}

- (NSAttributedString *)formattedHelpText:(NSString *)helpText {
    NSMutableAttributedString *result = [[NSMutableAttributedString alloc] init];
    NSMutableParagraphStyle *headingStyle = [[NSMutableParagraphStyle alloc] init];
    headingStyle.paragraphSpacing = 2;
    NSMutableParagraphStyle *bodyStyle = [[NSMutableParagraphStyle alloc] init];
    bodyStyle.lineSpacing = 2.5;
    bodyStyle.paragraphSpacing = 10;
    NSDictionary<NSAttributedStringKey, id> *headingAttributes = @{
        NSFontAttributeName: [NSFont systemFontOfSize:13.5 weight:NSFontWeightSemibold],
        NSForegroundColorAttributeName: AppTextPrimary(),
        NSParagraphStyleAttributeName: headingStyle,
    };
    NSDictionary<NSAttributedStringKey, id> *bodyAttributes = @{
        NSFontAttributeName: [NSFont systemFontOfSize:12 weight:NSFontWeightRegular],
        NSForegroundColorAttributeName: AppTextSecondary(),
        NSParagraphStyleAttributeName: bodyStyle,
    };
    NSArray<NSString *> *sections = [helpText componentsSeparatedByString:@"\n\n"];
    for (NSUInteger index = 0; index < sections.count; index++) {
        NSString *section = sections[index];
        NSRange lineBreak = [section rangeOfString:@"\n"];
        NSString *heading = lineBreak.location == NSNotFound
            ? section : [section substringToIndex:lineBreak.location];
        NSString *body = lineBreak.location == NSNotFound
            ? @"" : [section substringFromIndex:NSMaxRange(lineBreak)];
        if (heading.length > 0) {
            [result appendAttributedString:[[NSAttributedString alloc]
                initWithString:[heading stringByAppendingString:@"\n"]
                    attributes:headingAttributes]];
        }
        if (body.length > 0) {
            NSString *suffix = index + 1 < sections.count ? @"\n\n" : @"";
            [result appendAttributedString:[[NSAttributedString alloc]
                initWithString:[body stringByAppendingString:suffix]
                    attributes:bodyAttributes]];
        }
    }
    return result;
}

- (void)buildContentWithHelpText:(NSString *)helpText {
    NSView *content = self.window.contentView;
    NSStackView *stack = [[NSStackView alloc] initWithFrame:NSZeroRect];
    stack.translatesAutoresizingMaskIntoConstraints = NO;
    stack.orientation = NSUserInterfaceLayoutOrientationVertical;
    stack.alignment = NSLayoutAttributeLeading;
    stack.spacing = 10;
    [content addSubview:stack];
    [NSLayoutConstraint activateConstraints:@[
        [stack.leadingAnchor constraintEqualToAnchor:content.leadingAnchor constant:22],
        [stack.trailingAnchor constraintEqualToAnchor:content.trailingAnchor constant:-22],
        [stack.topAnchor constraintEqualToAnchor:content.topAnchor constant:18],
        [stack.bottomAnchor constraintEqualToAnchor:content.bottomAnchor constant:-18],
    ]];

    NSTextField *title = [NSTextField labelWithString:@"使用说明"];
    title.font = [NSFont systemFontOfSize:18 weight:NSFontWeightSemibold];
    title.textColor = AppTextPrimary();
    [stack addArrangedSubview:title];

    NSScrollView *scrollView = [[NSScrollView alloc] initWithFrame:NSZeroRect];
    scrollView.translatesAutoresizingMaskIntoConstraints = NO;
    scrollView.drawsBackground = NO;
    scrollView.borderType = NSNoBorder;
    scrollView.hasVerticalScroller = YES;
    scrollView.autohidesScrollers = YES;
    scrollView.scrollerStyle = NSScrollerStyleOverlay;
    [scrollView setContentHuggingPriority:NSLayoutPriorityDefaultLow
                          forOrientation:NSLayoutConstraintOrientationVertical];
    [scrollView setContentCompressionResistancePriority:NSLayoutPriorityDefaultLow
                                       forOrientation:NSLayoutConstraintOrientationVertical];

    self.textView = [[NSTextView alloc] initWithFrame:NSMakeRect(0, 0, 456, 390)];
    self.textView.editable = NO;
    self.textView.selectable = YES;
    self.textView.richText = YES;
    self.textView.drawsBackground = NO;
    self.textView.verticallyResizable = YES;
    self.textView.horizontallyResizable = NO;
    self.textView.autoresizingMask = NSViewWidthSizable;
    self.textView.textContainerInset = NSMakeSize(0, 0);
    self.textView.textContainer.lineFragmentPadding = 0;
    self.textView.textContainer.widthTracksTextView = YES;
    self.textView.textContainer.containerSize = NSMakeSize(456, CGFLOAT_MAX);
    [self.textView.textStorage setAttributedString:[self formattedHelpText:helpText]];
    scrollView.documentView = self.textView;
    [stack addArrangedSubview:scrollView];
    [scrollView.widthAnchor constraintEqualToAnchor:stack.widthAnchor].active = YES;
    [scrollView.heightAnchor constraintGreaterThanOrEqualToConstant:320].active = YES;

    NSButton *close = [NSButton buttonWithTitle:@"关闭"
                                         target:self
                                         action:@selector(closeHelp:)];
    close.translatesAutoresizingMaskIntoConstraints = NO;
    close.bezelStyle = NSBezelStyleRounded;
    close.font = [NSFont systemFontOfSize:12 weight:NSFontWeightMedium];
    close.keyEquivalent = @"\x1b";
    [close.widthAnchor constraintEqualToConstant:88].active = YES;
    NSStackView *footer = [NSStackView stackViewWithViews:@[FlexibleSpacer(), close]];
    footer.orientation = NSUserInterfaceLayoutOrientationHorizontal;
    footer.alignment = NSLayoutAttributeCenterY;
    [stack addArrangedSubview:footer];
    [footer.widthAnchor constraintEqualToAnchor:stack.widthAnchor].active = YES;
}

- (void)showHelp {
    NSRunningApplication *frontmost = NSWorkspace.sharedWorkspace.frontmostApplication;
    if (frontmost && ![frontmost.bundleIdentifier isEqualToString:NSBundle.mainBundle.bundleIdentifier]) {
        self.previousApplication = frontmost;
    }
    [self.window center];
    [self showWindow:nil];
    [self.window makeKeyAndOrderFront:nil];
    [NSApp activateIgnoringOtherApps:YES];
    [self.textView scrollRangeToVisible:NSMakeRange(0, 0)];
}

- (void)closeHelp:(id)sender {
    [self.window close];
}

- (void)windowWillClose:(NSNotification *)notification {
    NSRunningApplication *previous = self.previousApplication;
    self.previousApplication = nil;
    if (previous && !previous.terminated) {
        [previous activateWithOptions:0];
    } else if (self.hostWindow.isVisible) {
        [self.hostWindow orderFrontRegardless];
    }
}

@end

@interface CrateFlowScriptMessageProxy : NSObject <WKScriptMessageHandler>
@property(nonatomic, weak) id<WKScriptMessageHandler> target;
- (instancetype)initWithTarget:(id<WKScriptMessageHandler>)target;
@end

@implementation CrateFlowScriptMessageProxy

- (instancetype)initWithTarget:(id<WKScriptMessageHandler>)target {
    self = [super init];
    if (!self) {
        return nil;
    }
    _target = target;
    return self;
}

- (void)userContentController:(WKUserContentController *)userContentController
      didReceiveScriptMessage:(WKScriptMessage *)message {
    [self.target userContentController:userContentController
               didReceiveScriptMessage:message];
}

@end

@interface CrateFlowSessionHistoryWindowController : NSWindowController
    <NSWindowDelegate, WKNavigationDelegate, WKScriptMessageHandler>
@property(nonatomic, strong) WKWebView *webView;
@property(nonatomic, weak) NSWindow *hostWindow;
@property(nonatomic, strong) NSRunningApplication *previousApplication;
@property(nonatomic, strong) CrateFlowScriptMessageProxy *messageProxy;
@property(nonatomic, copy) NSString *pendingSelectedId;
@property(nonatomic, copy) void (^onEditSession)(NSDictionary *session);
@property(nonatomic, copy) void (^onDeleteSession)(NSDictionary *session);
- (void)showHistoryAtPath:(NSString *)htmlPath selectedId:(NSString *)sessionId;
- (void)reloadHistoryAtPath:(NSString *)htmlPath selectedId:(NSString *)sessionId;
@end

@implementation CrateFlowSessionHistoryWindowController

- (instancetype)init {
    NSRect frame = NSMakeRect(0, 0, 1040, 720);
    NSWindow *window = [[NSWindow alloc]
        initWithContentRect:frame
                  styleMask:(NSWindowStyleMaskTitled | NSWindowStyleMaskClosable
                             | NSWindowStyleMaskResizable | NSWindowStyleMaskMiniaturizable)
                    backing:NSBackingStoreBuffered
                      defer:NO];
    window.title = @"演出历史";
    window.releasedWhenClosed = NO;
    window.delegate = self;
    window.appearance = [NSAppearance appearanceNamed:NSAppearanceNameDarkAqua];
    window.level = NSFloatingWindowLevel;
    window.minSize = NSMakeSize(820, 540);
    window.backgroundColor = [NSColor colorWithSRGBRed:0.039 green:0.055 blue:0.086 alpha:1.0];
    window.titlebarAppearsTransparent = YES;
    window.movableByWindowBackground = YES;
    self = [super initWithWindow:window];
    if (!self) {
        return nil;
    }
    WKWebViewConfiguration *configuration = [[WKWebViewConfiguration alloc] init];
    configuration.suppressesIncrementalRendering = NO;
    WKUserContentController *contentController = [[WKUserContentController alloc] init];
    self.messageProxy = [[CrateFlowScriptMessageProxy alloc] initWithTarget:self];
    [contentController addScriptMessageHandler:self.messageProxy name:@"sessionAction"];
    configuration.userContentController = contentController;
    self.webView = [[WKWebView alloc] initWithFrame:frame configuration:configuration];
    self.webView.autoresizingMask = NSViewWidthSizable | NSViewHeightSizable;
    self.webView.underPageBackgroundColor = window.backgroundColor;
    self.webView.allowsBackForwardNavigationGestures = NO;
    self.webView.navigationDelegate = self;
    [window.contentView addSubview:self.webView];
    [window center];
    return self;
}

- (void)loadHistoryAtPath:(NSString *)htmlPath selectedId:(NSString *)sessionId {
    NSURL *fileURL = [NSURL fileURLWithPath:htmlPath];
    NSURL *accessRoot = [fileURL URLByDeletingLastPathComponent];
    self.pendingSelectedId = sessionId.length > 0 ? sessionId : nil;
    [self.webView loadFileURL:fileURL allowingReadAccessToURL:accessRoot];
}

- (void)showHistoryAtPath:(NSString *)htmlPath selectedId:(NSString *)sessionId {
    NSRunningApplication *frontmost = NSWorkspace.sharedWorkspace.frontmostApplication;
    if (frontmost && ![frontmost.bundleIdentifier isEqualToString:NSBundle.mainBundle.bundleIdentifier]) {
        self.previousApplication = frontmost;
    }
    [self loadHistoryAtPath:htmlPath selectedId:sessionId];
    [self.window center];
    [self showWindow:nil];
    [self.window makeKeyAndOrderFront:nil];
    [NSApp activateIgnoringOtherApps:YES];
}

- (void)reloadHistoryAtPath:(NSString *)htmlPath selectedId:(NSString *)sessionId {
    [self loadHistoryAtPath:htmlPath selectedId:sessionId];
}

- (void)webView:(WKWebView *)webView didFinishNavigation:(WKNavigation *)navigation {
    NSString *sessionId = self.pendingSelectedId;
    self.pendingSelectedId = nil;
    if (sessionId.length == 0) {
        return;
    }
    NSData *data = [NSJSONSerialization dataWithJSONObject:@[sessionId] options:0 error:nil];
    NSString *json = data
        ? [[NSString alloc] initWithData:data encoding:NSUTF8StringEncoding]
        : nil;
    if (json.length == 0) {
        return;
    }
    NSString *script = [NSString stringWithFormat:
        @"window.selectSessionById && window.selectSessionById((%@)[0]);", json];
    [webView evaluateJavaScript:script completionHandler:nil];
}

- (void)userContentController:(WKUserContentController *)userContentController
      didReceiveScriptMessage:(WKScriptMessage *)message {
    if (![message.name isEqualToString:@"sessionAction"]) {
        return;
    }
    NSDictionary *body = [message.body isKindOfClass:[NSDictionary class]]
        ? message.body : nil;
    if (!body) {
        return;
    }
    NSString *action = [body[@"action"] isKindOfClass:[NSString class]] ? body[@"action"] : @"";
    NSString *sessionId = [body[@"id"] isKindOfClass:[NSString class]] ? body[@"id"] : @"";
    if (sessionId.length == 0) {
        return;
    }
    NSMutableDictionary *session = [NSMutableDictionary dictionary];
    session[@"id"] = sessionId;
    for (NSString *key in @[@"name", @"date", @"venue"]) {
        id value = body[key];
        session[key] = [value isKindOfClass:[NSString class]] ? value : @"";
    }
    if ([action isEqualToString:@"edit"] && self.onEditSession) {
        self.onEditSession(session);
    } else if ([action isEqualToString:@"delete"] && self.onDeleteSession) {
        self.onDeleteSession(session);
    }
}

- (void)windowWillClose:(NSNotification *)notification {
    NSRunningApplication *previous = self.previousApplication;
    self.previousApplication = nil;
    if (previous && !previous.terminated) {
        [previous activateWithOptions:0];
    } else if (self.hostWindow.isVisible) {
        [self.hostWindow orderFrontRegardless];
    }
}

@end

@interface AppDelegate : NSObject <NSApplicationDelegate, NSWindowDelegate>
@property(nonatomic, strong) FloatingPanelWindow *window;
@property(nonatomic, strong) NSView *rootView;
@property(nonatomic, strong) FloatingLauncherView *launcherView;
@property(nonatomic, strong) NSScrollView *scrollView;
@property(nonatomic, copy) NSArray<NSLayoutConstraint *> *scrollConstraints;
@property(nonatomic, strong) NSView *documentView;
@property(nonatomic, strong) NSStackView *contentStack;
@property(nonatomic, assign) BOOL panelExpanded;
@property(nonatomic, assign) NSRect expandedFrame;

@property(nonatomic, strong) NSButton *autoSwitch;
@property(nonatomic, strong) NSTextField *autoSwitchLabel;
@property(nonatomic, strong) PanelView *autoSwitchPanel;
@property(nonatomic, strong) NSTextField *statusTitleLabel;
@property(nonatomic, strong) NSTextField *statusDetailLabel;
@property(nonatomic, strong) NSView *statusDot;
@property(nonatomic, strong) NSProgressIndicator *statusSpinner;

@property(nonatomic, strong) NSTextField *seratoSummaryLabel;
@property(nonatomic, strong) NSTextField *seratoOfflineLabel;
@property(nonatomic, strong) NSStackView *seratoFolderStack;

@property(nonatomic, strong) NSTextField *neteaseSummaryLabel;
@property(nonatomic, strong) NSTextField *neteaseDirectorySizeLabel;
@property(nonatomic, strong) NSTextField *neteaseDeletableSizeLabel;
@property(nonatomic, strong) NSButton *deleteSourceButton;

@property(nonatomic, strong) NSTextField *usbSummaryLabel;
@property(nonatomic, strong) NSTextField *usbPathLabel;
@property(nonatomic, strong) NSTextField *usbProgressLabel;
@property(nonatomic, strong) NSProgressIndicator *usbProgressBar;
@property(nonatomic, strong) NSButton *usbButton;
@property(nonatomic, strong) NSArray<NSDictionary *> *usbVolumes;
@property(nonatomic, strong) NSDictionary *selectedUSBVolume;
@property(nonatomic, copy) NSString *activeUSBExportPath;
@property(nonatomic, strong) NSTimer *usbPollTimer;

@property(nonatomic, strong) NSTextField *taskSummaryLabel;
@property(nonatomic, strong) NSTextField *taskDetailLabel;
@property(nonatomic, strong) NSButton *energyPauseButton;
@property(nonatomic, strong) NSDictionary *taskCenterPayload;
@property(nonatomic, assign) NSTimeInterval lastTaskCenterRefresh;
@property(nonatomic, assign) BOOL taskCenterInFlight;

@property(nonatomic, strong) BadgeView *calibrationStatusBadge;
@property(nonatomic, strong) NSTextField *calibrationTargetLabel;
@property(nonatomic, strong) NSTextField *calibrationTargetArtistLabel;
@property(nonatomic, strong) BadgeView *calibrationBandBadge;
@property(nonatomic, strong) EnergyGradientBarView *calibrationProgressView;
@property(nonatomic, strong) NSTextField *calibrationProgressLabel;
@property(nonatomic, strong) NSButton *calibrationLevel1Button;
@property(nonatomic, strong) NSButton *calibrationLevel2Button;
@property(nonatomic, strong) NSButton *calibrationLevel3Button;
@property(nonatomic, strong) NSButton *calibrationLevel4Button;
@property(nonatomic, strong) NSButton *calibrationLevel5Button;
@property(nonatomic, strong) NSButton *calibrationClearButton;
@property(nonatomic, strong) NSTextField *sessionSummaryLabel;
@property(nonatomic, strong) NSButton *sessionDetailsButton;
@property(nonatomic, strong) NSButton *sessionExportButton;
@property(nonatomic, strong) NSButton *sessionImportButton;
@property(nonatomic, strong) NSTextField *preflightSummaryLabel;
@property(nonatomic, strong) NSButton *preflightButton;
@property(nonatomic, strong) NSTextField *beatgridQualitySummaryLabel;
@property(nonatomic, strong) NSButton *beatgridQualityButton;

@property(nonatomic, strong) NSStackView *recentStack;
@property(nonatomic, strong) NSMutableDictionary *storageReport;
@property(nonatomic, strong) NSTextField *variableSummaryLabel;
@property(nonatomic, strong) NSButton *variableReportButton;
@property(nonatomic, assign) NSTimeInterval lastVariableRefresh;

@property(nonatomic, strong) NSSegmentedControl *tabControl;
@property(nonatomic, strong) NSStackView *recommendationsTabView;
@property(nonatomic, strong) NSStackView *discoveryTabView;
@property(nonatomic, strong) NSStackView *toolsTabView;
@property(nonatomic, strong) NSView *tabContainer;
@property(nonatomic, strong) NSView *activeTabView;
@property(nonatomic, copy) NSArray<NSLayoutConstraint *> *activeTabConstraints;
@property(nonatomic, assign) BOOL panelTransitioning;
@property(nonatomic, strong) NSSegmentedControl *deckControl;
@property(nonatomic, strong) DJSetButton *djSetButton;
@property(nonatomic, strong) NSImageView *nowPlayingCoverView;
@property(nonatomic, strong) NSTextField *nowPlayingTitleLabel;
@property(nonatomic, strong) NSTextField *nowPlayingMetaLabel;
@property(nonatomic, strong) BadgeView *nowPlayingKeyLabel;
@property(nonatomic, strong) BadgeView *nowPlayingBPMLabel;
@property(nonatomic, strong) NSTextField *nowPlayingPlayCountLabel;
@property(nonatomic, strong) NSCache<NSString *, NSImage *> *coverCache;
@property(nonatomic, strong) NSStackView *recommendationListStack;
@property(nonatomic, strong) NSScrollView *recommendationsScrollView;
@property(nonatomic, strong) NSView *recommendationListContainer;
@property(nonatomic, strong) NSTextField *recommendationEmptyLabel;
@property(nonatomic, strong) NSScrollView *discoveryScrollView;
@property(nonatomic, strong) NSStackView *discoveryListStack;
@property(nonatomic, strong) NSTextField *discoverySourceLabel;
@property(nonatomic, strong) NSTextField *discoveryHintLabel;
@property(nonatomic, strong) NSDictionary *discoveryPayload;
@property(nonatomic, assign) NSTimeInterval discoveryUpdatedAt;
@property(nonatomic, strong) NSSegmentedControl *recommendationModeControl;
@property(nonatomic, strong) NSTextField *recommendationRangeLabel;
@property(nonatomic, copy) NSString *recommendationMode;
@property(nonatomic, strong) NSButton *pinButton;
@property(nonatomic, strong) NSButton *beatgridButton;
@property(nonatomic, strong) NSTextField *beatgridResultLabel;
@property(nonatomic, strong) NSView *toastOverlay;
@property(nonatomic, strong) NSTextField *toastLabel;
@property(nonatomic, strong) NSDictionary *recommendationPayload;
@property(nonatomic, copy) NSString *currentTrackFilePath;
@property(nonatomic, copy) NSString *currentTrackTitle;
@property(nonatomic, copy) NSString *currentTrackArtist;
@property(nonatomic, copy) NSString *currentTrackGenre;
@property(nonatomic, assign) double currentTrackBPM;
@property(nonatomic, copy) NSString *lastRecommendationSignature;
@property(nonatomic, copy) NSString *recommendationContextKey;
@property(nonatomic, strong) NSMutableDictionary<NSString *, NSMutableSet<NSString *> *> *consumedRecommendationByContext;
@property(nonatomic, assign) NSInteger selectedDeck;
@property(nonatomic, assign) BOOL manualDeckSelection;
@property(nonatomic, assign) BOOL pinned;
@property(nonatomic, assign) BOOL beatgridInFlight;
@property(nonatomic, assign) BOOL recommendationLoadInFlight;
@property(nonatomic, assign) BOOL djSetActive;
@property(nonatomic, assign) BOOL djSetInFlight;
@property(nonatomic, assign) NSInteger djSetPlayedCount;
@property(nonatomic, assign) NSInteger djSetLearnedSessions;
@property(nonatomic, assign) NSInteger djSetLearnedTransitions;
@property(nonatomic, assign) NSTimeInterval lastRecommendationTimestamp;
@property(nonatomic, assign) NSTimeInterval lastRecommendationFileMTime;
@property(nonatomic, strong) dispatch_queue_t liveBPMQueue;
@property(nonatomic, assign) BOOL liveBPMSampleInFlight;
@property(nonatomic, assign) NSTimeInterval lastLiveBPMSample;
@property(nonatomic, assign) NSTimeInterval liveBPMSampleStartedAt;
@property(nonatomic, assign) NSTimeInterval lastLiveBPMChangeAt;
@property(nonatomic, assign) NSUInteger liveBPMSampleGeneration;
@property(nonatomic, assign) NSUInteger previousLiveDeckMask;
@property(nonatomic, assign) BOOL liveBPMWorkerRunning;
@property(nonatomic, copy) NSString *lastActiveLiveDeckSignature;
@property(nonatomic, strong) NSMutableDictionary *stableLiveDeckBPM;
@property(nonatomic, strong) NSMutableDictionary *pendingLiveDeckBPM;
@property(nonatomic, strong) NSMutableDictionary<NSString *, NSNumber *> *missingLiveDeckBPM;
@property(nonatomic, assign) NSInteger toastGeneration;

@property(nonatomic, strong) dispatch_source_t pollTimer;
@property(atomic, assign) BOOL pollTickPending;
@property(nonatomic, strong) id<NSObject> processActivity;
@property(nonatomic, assign) BOOL screenBPMTrackingEnabled;
@property(nonatomic, strong) NSTask *watcherTask;
@property(nonatomic, strong) NSTask *recommenderTask;
@property(nonatomic, strong) NSTask *discoveryTask;
@property(nonatomic, strong) NSTask *beatgridTask;
@property(nonatomic, copy) NSString *resolvedPythonPath;
@property(nonatomic, strong) dispatch_queue_t workerQueue;
@property(nonatomic, strong) dispatch_queue_t uiAutomationQueue;
@property(nonatomic, strong) dispatch_queue_t discoveryQueue;

@property(atomic, assign) BOOL autoEnabled;
@property(atomic, assign) BOOL uiBatchRunning;
@property(nonatomic, assign) BOOL statusInFlight;
@property(nonatomic, assign) BOOL storageInFlight;
@property(nonatomic, assign) BOOL usbExportInFlight;
@property(nonatomic, strong) NSDictionary *pipelineStatus;
@property(nonatomic, assign) NSTimeInterval retryAfter;
@property(nonatomic, assign) NSTimeInterval completionMessageUntil;
@property(nonatomic, copy) NSString *lastCompletionDetail;
@property(nonatomic, copy) NSString *lastAutomationError;
@property(nonatomic, assign) NSTimeInterval lastStorageRefresh;
@property(nonatomic, assign) NSTimeInterval lastIdleStatusRefresh;
@property(nonatomic, assign) NSTimeInterval lastConvertedCountRefresh;
@property(nonatomic, assign) NSInteger cachedConvertedTrackCount;
@property(nonatomic, assign) NSTimeInterval recommenderRetryAfter;
@property(nonatomic, assign) NSTimeInterval discoveryRetryAfter;
@property(nonatomic, assign) NSTimeInterval lastDiscoveryFileMTime;
@property(nonatomic, strong) NSDateFormatter *dateFormatter;
@property(nonatomic, assign) BOOL didPromptForPermissions;
@property(nonatomic, strong) CrateFlowSettingsWindowController *settingsWindowController;
@property(nonatomic, strong) CrateFlowHelpWindowController *helpWindowController;
@property(nonatomic, strong) CrateFlowSessionHistoryWindowController *sessionHistoryWindowController;
@property(nonatomic, strong) CrateFlowPermissionsWindowController *permissionsWindowController;
@property(nonatomic, assign) BOOL configuredServicesStarted;
- (void)scrollContentToTop;
- (void)refreshVisibleToolsPanels;
- (void)updateAutoSwitchAppearance;
- (void)sampleLiveDeckBPMsIfNeeded;
- (void)applyLiveDeckBPMSample:(NSDictionary *)sample;
- (void)publishLiveDeckBPMStateWithRefresh:(BOOL)refresh;
- (void)clearLiveDeckBPMStateIfNeeded;
- (NSUInteger)activeLiveDeckMask;
@end

@implementation AppDelegate

- (void)applicationDidFinishLaunching:(NSNotification *)notification {
    // CrateFlow is a floating, non-activating panel. Without an explicit
    // activity assertion macOS App Nap can suspend its timer while another
    // app, such as Serato, is frontmost.
    self.processActivity = [[NSProcessInfo processInfo]
        beginActivityWithOptions:
            (NSActivityUserInitiatedAllowingIdleSystemSleep
                | NSActivityLatencyCritical)
                          reason:@"CrateFlow realtime DJ recommendations"];
    self.screenBPMTrackingEnabled =
        ConfiguredBool(@"screen_bpm_tracking_enabled", NO);
    self.workerQueue = dispatch_queue_create("com.a1234.music-auto.v2.worker", DISPATCH_QUEUE_SERIAL);
    self.uiAutomationQueue = dispatch_queue_create("com.a1234.music-auto.v2.ui-automation", DISPATCH_QUEUE_SERIAL);
    self.discoveryQueue = dispatch_queue_create("com.a1234.music-auto.v2.discovery", DISPATCH_QUEUE_SERIAL);
    self.liveBPMQueue = dispatch_queue_create(
        "com.a1234.music-auto.v2.live-bpm",
        DISPATCH_QUEUE_SERIAL
    );
    self.stableLiveDeckBPM = [NSMutableDictionary dictionary];
    self.pendingLiveDeckBPM = [NSMutableDictionary dictionary];
    self.missingLiveDeckBPM = [NSMutableDictionary dictionary];
    self.lastActiveLiveDeckSignature = @"";
    self.consumedRecommendationByContext = [NSMutableDictionary dictionary];
    self.recommendationContextKey = @"";
    [self writeJSON:ProjectPath(@"state/live_deck_bpm.json")
              value:@{@"updated_at": @([[NSDate date] timeIntervalSince1970])}];
    self.storageReport = [NSMutableDictionary dictionary];
    self.dateFormatter = [[NSDateFormatter alloc] init];
    self.dateFormatter.dateFormat = @"MM-dd HH:mm";
    self.usbVolumes = @[];
    self.pinned = YES;
    self.selectedDeck = 2;
    self.manualDeckSelection = NO;
    self.djSetActive = NO;
    self.djSetPlayedCount = 0;
    self.djSetLearnedSessions = 0;
    self.djSetLearnedTransitions = 0;
    self.taskCenterPayload = @{};
    self.currentTrackTitle = @"";
    self.currentTrackArtist = @"";
    self.currentTrackGenre = @"";
    self.currentTrackBPM = 0.0;
    self.recommendationMode = [self loadRecommendationMode];
    self.coverCache = [[NSCache alloc] init];
    self.coverCache.countLimit = 48;

    [self buildWindow];
    [self refreshUSBVolumes];
    [self refreshUI];

    dispatch_queue_t pollQueue = dispatch_queue_create(
        "com.a1234.music-auto.v2.poll",
        DISPATCH_QUEUE_SERIAL
    );
    self.pollTimer = dispatch_source_create(
        DISPATCH_SOURCE_TYPE_TIMER,
        0,
        0,
        pollQueue
    );
    uint64_t pollInterval = 200 * NSEC_PER_MSEC;
    dispatch_source_set_timer(
        self.pollTimer,
        dispatch_time(DISPATCH_TIME_NOW, pollInterval),
        pollInterval,
        30 * NSEC_PER_MSEC
    );
    __weak AppDelegate *weakSelf = self;
    dispatch_source_set_event_handler(self.pollTimer, ^{
        AppDelegate *strongSelf = weakSelf;
        if (!strongSelf || strongSelf.pollTickPending) {
            return;
        }
        strongSelf.pollTickPending = YES;
        dispatch_async(dispatch_get_main_queue(), ^{
            AppDelegate *mainSelf = weakSelf;
            if (!mainSelf) {
                return;
            }
            [mainSelf tick];
            mainSelf.pollTickPending = NO;
        });
    });
    dispatch_resume(self.pollTimer);
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(0.25 * NSEC_PER_SEC)),
                   dispatch_get_main_queue(), ^{
        [self beginOnboardingIfNeeded];
    });
}

- (BOOL)applicationShouldTerminateAfterLastWindowClosed:(NSApplication *)sender {
    return NO;
}

- (BOOL)applicationShouldHandleReopen:(NSApplication *)sender
                    hasVisibleWindows:(BOOL)flag {
    [self.window orderFrontRegardless];
    return YES;
}

- (void)applicationWillTerminate:(NSNotification *)notification {
    if (self.processActivity) {
        [[NSProcessInfo processInfo] endActivity:self.processActivity];
        self.processActivity = nil;
    }
    dispatch_source_cancel(self.pollTimer);
    self.pollTimer = nil;
    [self.usbPollTimer invalidate];
    [self stopWatcher];
    [self stopRecommender];
    [self stopDiscoveryWatcher];
    if (self.beatgridTask && self.beatgridTask.isRunning) {
        [self.beatgridTask terminate];
    }
}

- (BOOL)windowShouldClose:(NSWindow *)sender {
    if (self.usbExportInFlight) {
        [self showAlert:@"任务正在运行" informative:@"请等待当前任务完成后再关闭窗口。"];
        return NO;
    }
    return YES;
}

#pragma mark - Window

- (void)buildWindow {
    NSSize expandedSize = NSMakeSize(kExpandedPanelWidth, kExpandedPanelHeight);
    NSSize compactSize = NSMakeSize(kCompactPanelSize, kCompactPanelSize);
    NSRect frame = NSMakeRect(0, 0, expandedSize.width, expandedSize.height);
    self.window = [[FloatingPanelWindow alloc]
        initWithContentRect:frame
                  styleMask:(NSWindowStyleMaskBorderless
                             | NSWindowStyleMaskNonactivatingPanel)
                    backing:NSBackingStoreBuffered
                      defer:NO];
    self.window.title = AppDisplayName();
    self.window.movableByWindowBackground = NO;
    self.window.opaque = NO;
    self.window.backgroundColor = [NSColor clearColor];
    self.window.appearance = [NSAppearance appearanceNamed:NSAppearanceNameDarkAqua];
    self.window.becomesKeyOnlyIfNeeded = YES;
    self.window.collectionBehavior = NSWindowCollectionBehaviorCanJoinAllSpaces
        | NSWindowCollectionBehaviorFullScreenAuxiliary
        | NSWindowCollectionBehaviorStationary
        | NSWindowCollectionBehaviorIgnoresCycle;
    self.window.hidesOnDeactivate = NO;
    self.window.acceptsMouseMovedEvents = YES;
    self.window.hasShadow = YES;
    self.window.delegate = self;
    self.window.level = self.pinned ? NSFloatingWindowLevel : NSNormalWindowLevel;
    NSRect visible = NSScreen.mainScreen.visibleFrame;
    NSRect initialExpanded = frame;
    initialExpanded.origin.x = NSMaxX(visible) - expandedSize.width - kExpandedPanelInset;
    initialExpanded.origin.y = NSMaxY(visible) - expandedSize.height - kExpandedPanelInset;
    self.expandedFrame = ClampFrameToVisibleFrame(initialExpanded, visible);

    self.rootView = [[NSView alloc] initWithFrame:frame];
    self.rootView.autoresizingMask = NSViewWidthSizable | NSViewHeightSizable;
    self.rootView.wantsLayer = YES;
    self.rootView.layer.backgroundColor = AppBackgroundColor().CGColor;
    self.rootView.layer.cornerRadius = 14.0;
    self.rootView.layer.masksToBounds = YES;
    self.window.contentView = self.rootView;

    self.scrollView = [[NSScrollView alloc] initWithFrame:frame];
    self.scrollView.translatesAutoresizingMaskIntoConstraints = NO;
    self.scrollView.hasVerticalScroller = YES;
    self.scrollView.autohidesScrollers = YES;
    self.scrollView.scrollerStyle = NSScrollerStyleOverlay;
    self.scrollView.drawsBackground = NO;
    self.scrollView.borderType = NSNoBorder;
    [self.rootView addSubview:self.scrollView];

    NSLayoutConstraint *top = [self.scrollView.topAnchor constraintEqualToAnchor:self.rootView.topAnchor];
    NSLayoutConstraint *bottom = [self.scrollView.bottomAnchor constraintEqualToAnchor:self.rootView.bottomAnchor];
    NSLayoutConstraint *leading = [self.scrollView.leadingAnchor constraintEqualToAnchor:self.rootView.leadingAnchor];
    NSLayoutConstraint *trailing = [self.scrollView.trailingAnchor constraintEqualToAnchor:self.rootView.trailingAnchor];
    self.scrollConstraints = @[top, bottom, leading, trailing];
    [NSLayoutConstraint activateConstraints:self.scrollConstraints];

    self.documentView = [[NSView alloc]
        initWithFrame:NSMakeRect(0, 0, expandedSize.width, expandedSize.height)];
    self.documentView.translatesAutoresizingMaskIntoConstraints = NO;
    self.scrollView.documentView = self.documentView;

    self.contentStack = [[NSStackView alloc] initWithFrame:NSZeroRect];
    self.contentStack.translatesAutoresizingMaskIntoConstraints = NO;
    self.contentStack.orientation = NSUserInterfaceLayoutOrientationVertical;
    self.contentStack.alignment = NSLayoutAttributeLeading;
    self.contentStack.spacing = 6;
    [self.documentView addSubview:self.contentStack];

    [NSLayoutConstraint activateConstraints:@[
        [self.documentView.widthAnchor constraintEqualToAnchor:self.scrollView.contentView.widthAnchor],
        [self.documentView.heightAnchor constraintGreaterThanOrEqualToAnchor:self.scrollView.contentView.heightAnchor],
        [self.contentStack.leadingAnchor constraintEqualToAnchor:self.documentView.leadingAnchor constant:10],
        [self.contentStack.trailingAnchor constraintEqualToAnchor:self.documentView.trailingAnchor constant:-10],
        [self.contentStack.topAnchor constraintEqualToAnchor:self.documentView.topAnchor constant:8],
        [self.contentStack.bottomAnchor constraintEqualToAnchor:self.documentView.bottomAnchor constant:-8],
    ]];

    [self addHeaderSection];
    [self addStatusPanel];
    [self addTabControl];

    self.recommendationsTabView = [self verticalStackWithViews:@[] spacing:8];
    self.toolsTabView = [self verticalStackWithViews:@[] spacing:8];
    [self addRecommendationsSection];
    [self addDiscoverySection];
    [self addSessionSummaryPanel];
    [self addPreflightPanel];
    [self addEnergyCalibrationPanel];
    [self addSeratoPanel];
    [self addNeteasePanel];
    [self addUSBPanel];
    [self addTaskCenterPanel];
    [self addBeatgridQualityPanel];
    [self addRecentSection];
    self.tabContainer = [[NSView alloc] initWithFrame:NSZeroRect];
    self.tabContainer.translatesAutoresizingMaskIntoConstraints = NO;
    [self appendFullWidthView:self.tabContainer];
    [self showTabAtIndex:0];
    [self updatePinButton];

    self.launcherView = [[FloatingLauncherView alloc]
        initWithTarget:self
                action:@selector(toggleExpanded:)];
    [self.rootView addSubview:self.launcherView];
    [NSLayoutConstraint activateConstraints:@[
        [self.launcherView.leadingAnchor constraintEqualToAnchor:self.rootView.leadingAnchor],
        [self.launcherView.trailingAnchor constraintEqualToAnchor:self.rootView.trailingAnchor],
        [self.launcherView.topAnchor constraintEqualToAnchor:self.rootView.topAnchor],
        [self.launcherView.bottomAnchor constraintEqualToAnchor:self.rootView.bottomAnchor],
    ]];
    [self addToastOverlay];

    self.panelExpanded = NO;
    [NSLayoutConstraint deactivateConstraints:self.scrollConstraints];
    [self.scrollView removeFromSuperview];
    self.launcherView.hidden = NO;
    self.rootView.layer.backgroundColor = [NSColor clearColor].CGColor;
    self.rootView.layer.cornerRadius = 0.0;
    self.rootView.layer.masksToBounds = NO;
    NSRect compactFrame = NSMakeRect(
        NSMaxX(visible) - compactSize.width - kExpandedPanelInset,
        NSMaxY(visible) - compactSize.height - kExpandedPanelInset,
        compactSize.width,
        compactSize.height
    );
    self.window.lockedFrameSize = compactSize;
    [self.window setFrame:ClampFrameToVisibleFrame(compactFrame, visible)
                  display:NO];
    [self.window orderFrontRegardless];
}

- (NSTextField *)labelWithText:(NSString *)text
                           size:(CGFloat)size
                         weight:(NSFontWeight)weight
                          color:(NSColor *)color {
    return MakeLabel(text, size, weight, color);
}

- (NSTextField *)pathLabelWithText:(NSString *)text {
    NSTextField *label = [NSTextField labelWithString:text ?: @""];
    label.translatesAutoresizingMaskIntoConstraints = NO;
    label.font = [NSFont monospacedSystemFontOfSize:10 weight:NSFontWeightRegular];
    label.textColor = [NSColor secondaryLabelColor];
    label.lineBreakMode = NSLineBreakByTruncatingMiddle;
    label.maximumNumberOfLines = 1;
    label.selectable = YES;
    label.toolTip = text;
    [label setContentCompressionResistancePriority:NSLayoutPriorityDefaultLow
                                  forOrientation:NSLayoutConstraintOrientationHorizontal];
    return label;
}

- (NSStackView *)verticalStackWithViews:(NSArray<NSView *> *)views spacing:(CGFloat)spacing {
    NSStackView *stack = [NSStackView stackViewWithViews:views ?: @[]];
    stack.translatesAutoresizingMaskIntoConstraints = NO;
    stack.orientation = NSUserInterfaceLayoutOrientationVertical;
    stack.alignment = NSLayoutAttributeLeading;
    stack.spacing = spacing;
    return stack;
}

- (NSStackView *)horizontalStackWithViews:(NSArray<NSView *> *)views spacing:(CGFloat)spacing {
    NSStackView *stack = [NSStackView stackViewWithViews:views ?: @[]];
    stack.translatesAutoresizingMaskIntoConstraints = NO;
    stack.orientation = NSUserInterfaceLayoutOrientationHorizontal;
    stack.alignment = NSLayoutAttributeCenterY;
    stack.spacing = spacing;
    stack.distribution = NSStackViewDistributionFill;
    return stack;
}

- (PanelView *)panelWithContent:(NSView *)content {
    PanelView *panel = [[PanelView alloc] initWithFrame:NSZeroRect];
    [panel addSubview:content];
    [NSLayoutConstraint activateConstraints:@[
        [content.leadingAnchor constraintEqualToAnchor:panel.leadingAnchor constant:10],
        [content.trailingAnchor constraintEqualToAnchor:panel.trailingAnchor constant:-10],
        [content.topAnchor constraintEqualToAnchor:panel.topAnchor constant:8],
        [content.bottomAnchor constraintEqualToAnchor:panel.bottomAnchor constant:-8],
    ]];
    return panel;
}

- (void)appendView:(NSView *)view toStack:(NSStackView *)stack {
    [stack addArrangedSubview:view];
    [view.widthAnchor constraintEqualToAnchor:stack.widthAnchor].active = YES;
}

- (void)appendFullWidthView:(NSView *)view {
    [self appendView:view toStack:self.contentStack];
}

- (void)appendRecommendationView:(NSView *)view {
    [self appendView:view toStack:self.recommendationsTabView];
}

- (void)appendDiscoveryView:(NSView *)view {
    [self appendView:view toStack:self.discoveryTabView];
}

- (void)appendToolsView:(NSView *)view {
    [self appendView:view toStack:self.toolsTabView];
}

- (NSTextField *)sectionTitleLabel:(NSString *)title {
    return [self labelWithText:title
                          size:11.5
                        weight:NSFontWeightSemibold
                         color:AppTextMuted()];
}

- (NSTextField *)panelTitleLabel:(NSString *)title {
    return [self labelWithText:title
                         size:14.5
                       weight:NSFontWeightSemibold
                        color:AppTextPrimary()];
}

- (NSTextField *)panelSubtitleLabel:(NSString *)text {
    return [self labelWithText:text
                         size:11.5
                       weight:NSFontWeightRegular
                        color:AppTextSecondary()];
}

- (NSStackView *)panelTitlesStackWithViews:(NSArray<NSView *> *)views spacing:(CGFloat)spacing {
    for (NSView *view in views) {
        if ([view isKindOfClass:[NSTextField class]]) {
            [view setContentCompressionResistancePriority:NSLayoutPriorityDefaultLow
                                           forOrientation:NSLayoutConstraintOrientationHorizontal];
            [view setContentHuggingPriority:NSLayoutPriorityDefaultLow
                             forOrientation:NSLayoutConstraintOrientationHorizontal];
        }
    }
    NSStackView *titles = [self verticalStackWithViews:views spacing:spacing];
    [titles setContentCompressionResistancePriority:NSLayoutPriorityDefaultLow
                                     forOrientation:NSLayoutConstraintOrientationHorizontal];
    return titles;
}

- (NSImage *)symbolImageNamed:(NSString *)symbolName
                    pointSize:(CGFloat)size
                       weight:(NSFontWeight)weight {
    NSImage *image = [NSImage imageWithSystemSymbolName:symbolName
                                accessibilityDescription:nil];
    if (!image) {
        image = [NSImage imageWithSystemSymbolName:@"sparkles"
                          accessibilityDescription:nil];
    }
    NSImageSymbolConfiguration *configuration =
        [NSImageSymbolConfiguration configurationWithPointSize:size weight:weight];
    return [image imageWithSymbolConfiguration:configuration] ?: image;
}

- (NSView *)iconTileNamed:(NSString *)symbolName color:(NSColor *)color {
    PanelView *tile = [[PanelView alloc] initWithFrame:NSZeroRect];
    tile.cornerRadius = 10.0;
    tile.fillColor = [color colorWithAlphaComponent:0.17];
    tile.strokeColor = [color colorWithAlphaComponent:0.32];
    NSImageView *imageView = [[NSImageView alloc] initWithFrame:NSZeroRect];
    imageView.translatesAutoresizingMaskIntoConstraints = NO;
    imageView.image = [self symbolImageNamed:symbolName
                                   pointSize:15
                                      weight:NSFontWeightSemibold];
    imageView.contentTintColor = color;
    [tile addSubview:imageView];
    [NSLayoutConstraint activateConstraints:@[
        [tile.widthAnchor constraintEqualToConstant:34],
        [tile.heightAnchor constraintEqualToConstant:34],
        [imageView.centerXAnchor constraintEqualToAnchor:tile.centerXAnchor],
        [imageView.centerYAnchor constraintEqualToAnchor:tile.centerYAnchor],
    ]];
    return tile;
}

- (NSButton *)iconButtonWithSymbol:(NSString *)symbolName
                            target:(id)target
                            action:(SEL)action
                           tooltip:(NSString *)tooltip {
    NSImage *image = [self symbolImageNamed:symbolName
                                  pointSize:13.5
                                     weight:NSFontWeightSemibold];
    NSButton *button = [NSButton buttonWithImage:image target:target action:action];
    button.translatesAutoresizingMaskIntoConstraints = NO;
    button.bezelStyle = NSBezelStyleAccessoryBarAction;
    button.focusRingType = NSFocusRingTypeNone;
    button.toolTip = tooltip;
    button.contentTintColor = AppTextSecondary();
    [button.widthAnchor constraintEqualToConstant:30].active = YES;
    [button.heightAnchor constraintEqualToConstant:28].active = YES;
    return button;
}

- (NSButton *)actionButtonWithTitle:(NSString *)title
                             symbol:(NSString *)symbolName
                             target:(id)target
                             action:(SEL)action {
    NSButton *button = [NSButton buttonWithTitle:title target:target action:action];
    button.translatesAutoresizingMaskIntoConstraints = NO;
    button.bezelStyle = NSBezelStyleRounded;
    button.focusRingType = NSFocusRingTypeNone;
    button.controlSize = NSControlSizeSmall;
    button.font = [NSFont systemFontOfSize:12 weight:NSFontWeightMedium];
    if (symbolName.length > 0) {
        button.image = [self symbolImageNamed:symbolName
                                    pointSize:11.5
                                       weight:NSFontWeightSemibold];
        button.imagePosition = NSImageLeading;
        button.imageHugsTitle = YES;
    }
    return button;
}

- (void)toggleExpanded:(id)sender {
    [self updatePanelExpanded:!self.panelExpanded];
}

- (void)collapseWindow:(id)sender {
    if (self.panelExpanded) {
        [self updatePanelExpanded:NO];
    }
}

- (void)terminateApp:(id)sender {
    [NSApp terminate:nil];
}

- (void)animatePanelCornerRadiusFrom:(CGFloat)from
                                  to:(CGFloat)to
                            duration:(NSTimeInterval)duration {
    CALayer *layer = self.rootView.layer;
    CABasicAnimation *animation =
        [CABasicAnimation animationWithKeyPath:@"cornerRadius"];
    animation.fromValue = @(from);
    animation.toValue = @(to);
    animation.duration = duration;
    animation.timingFunction =
        [CAMediaTimingFunction functionWithName:kCAMediaTimingFunctionEaseInEaseOut];
    [CATransaction begin];
    [CATransaction setDisableActions:YES];
    layer.cornerRadius = to;
    [CATransaction commit];
    [layer addAnimation:animation forKey:@"panelCornerRadius"];
}

- (void)updatePanelExpanded:(BOOL)expanded {
    if (self.panelTransitioning || self.panelExpanded == expanded) {
        return;
    }
    NSScreen *screen = self.window.screen ?: NSScreen.mainScreen;
    NSRect visible = screen.visibleFrame;
    NSRect current = self.window.frame;
    self.panelTransitioning = YES;
    self.panelExpanded = expanded;
    __weak AppDelegate *weakSelf = self;

    if (expanded) {
        NSRect target = self.expandedFrame;
        if (target.size.width < kExpandedPanelWidth - 1.0
            || target.size.height < kExpandedPanelHeight - 1.0) {
            target.size = NSMakeSize(kExpandedPanelWidth,
                                     kExpandedPanelHeight);
        }
        target.origin.x = NSMidX(current) - target.size.width * 0.5;
        target.origin.y = NSMidY(current) - target.size.height * 0.5;
        target = ClampFrameToVisibleFrame(target, visible);
        target.origin.x = MIN(NSMaxX(visible) - target.size.width - kExpandedPanelInset,
                              MAX(NSMinX(visible) + kExpandedPanelInset,
                                  target.origin.x));
        target.origin.y = MIN(NSMaxY(visible) - target.size.height - kExpandedPanelInset,
                              MAX(NSMinY(visible) + kExpandedPanelInset,
                                  target.origin.y));
        self.expandedFrame = target;
        self.window.lockedFrameSize = target.size;
        self.window.allowsAnimatedSizeChange = YES;
        self.rootView.layer.backgroundColor = AppBackgroundColor().CGColor;
        self.rootView.layer.masksToBounds = YES;
        [self.window invalidateShadow];
        [self animatePanelCornerRadiusFrom:kCompactPanelSize * 0.5
                                        to:14.0
                                  duration:0.22];
        self.launcherView.hidden = YES;
        [self.window orderFrontRegardless];

        [NSAnimationContext runAnimationGroup:^(NSAnimationContext *context) {
            context.duration = 0.22;
            context.timingFunction =
                [CAMediaTimingFunction functionWithName:kCAMediaTimingFunctionEaseInEaseOut];
            [self.window.animator setFrame:target display:YES];
        } completionHandler:^{
            AppDelegate *strongSelf = weakSelf;
            if (!strongSelf) {
                return;
            }
            strongSelf.window.allowsAnimatedSizeChange = NO;
            NSScreen *currentScreen = strongSelf.window.screen
                ?: [NSScreen mainScreen];
            NSRect settled = ClampFrameToVisibleFrame(
                strongSelf.window.frame,
                currentScreen.visibleFrame
            );
            if (!NSEqualRects(settled, strongSelf.window.frame)) {
                [strongSelf.window setFrame:settled display:YES];
            }
            strongSelf.expandedFrame = settled;
            if (!strongSelf.scrollView.superview) {
                [strongSelf.rootView addSubview:strongSelf.scrollView
                                      positioned:NSWindowBelow
                                      relativeTo:strongSelf.launcherView];
                [NSLayoutConstraint activateConstraints:strongSelf.scrollConstraints];
            }
            strongSelf.scrollView.hidden = NO;
            strongSelf.scrollView.alphaValue = 0.0;
            [strongSelf.window.contentView layoutSubtreeIfNeeded];
            [strongSelf.documentView layoutSubtreeIfNeeded];
            [strongSelf scrollContentToTop];
            [NSAnimationContext runAnimationGroup:^(NSAnimationContext *context) {
                context.duration = 0.12;
                context.timingFunction =
                    [CAMediaTimingFunction functionWithName:kCAMediaTimingFunctionEaseOut];
                strongSelf.scrollView.animator.alphaValue = 1.0;
            } completionHandler:^{
                strongSelf.scrollView.alphaValue = 1.0;
                strongSelf.panelTransitioning = NO;
                if (strongSelf.tabControl.selectedSegment == 1) {
                    [strongSelf refreshVisibleToolsPanels];
                }
            }];
        }];
    } else {
        self.expandedFrame = current;
        NSRect target = NSMakeRect(
            NSMidX(current) - kCompactPanelSize * 0.5,
            NSMidY(current) - kCompactPanelSize * 0.5,
            kCompactPanelSize,
            kCompactPanelSize
        );
        target = ClampFrameToVisibleFrame(target, visible);
        self.window.lockedFrameSize = target.size;
        [NSAnimationContext runAnimationGroup:^(NSAnimationContext *context) {
            context.duration = 0.07;
            context.timingFunction =
                [CAMediaTimingFunction functionWithName:kCAMediaTimingFunctionEaseIn];
            self.scrollView.animator.alphaValue = 0.0;
        } completionHandler:^{
            AppDelegate *strongSelf = weakSelf;
            if (!strongSelf) {
                return;
            }
            [NSLayoutConstraint deactivateConstraints:strongSelf.scrollConstraints];
            [strongSelf.scrollView removeFromSuperview];
            strongSelf.scrollView.hidden = YES;
            strongSelf.scrollView.alphaValue = 1.0;
            strongSelf.window.allowsAnimatedSizeChange = YES;
            [strongSelf animatePanelCornerRadiusFrom:14.0
                                                  to:kCompactPanelSize * 0.5
                                            duration:0.18];
            [NSAnimationContext runAnimationGroup:^(NSAnimationContext *context) {
                context.duration = 0.18;
                context.timingFunction =
                    [CAMediaTimingFunction functionWithName:kCAMediaTimingFunctionEaseInEaseOut];
                [strongSelf.window.animator setFrame:target display:YES];
            } completionHandler:^{
                strongSelf.window.allowsAnimatedSizeChange = NO;
                [strongSelf.window setFrame:target display:NO];
                strongSelf.rootView.layer.backgroundColor = [NSColor clearColor].CGColor;
                [CATransaction begin];
                [CATransaction setDisableActions:YES];
                strongSelf.rootView.layer.cornerRadius = 0.0;
                strongSelf.rootView.layer.masksToBounds = NO;
                [CATransaction commit];
                strongSelf.toastGeneration += 1;
                strongSelf.toastOverlay.hidden = YES;
                strongSelf.launcherView.hidden = NO;
                strongSelf.launcherView.alphaValue = 1.0;
                [strongSelf.window invalidateShadow];
                strongSelf.panelTransitioning = NO;
            }];
        }];
    }
}

- (void)addHeaderSection {
    NSButton *appIconButton = [NSButton buttonWithImage:AppIconImage()
                                                target:self
                                                action:@selector(collapseWindow:)];
    appIconButton.translatesAutoresizingMaskIntoConstraints = NO;
    appIconButton.bordered = NO;
    appIconButton.imageScaling = NSImageScaleProportionallyUpOrDown;
    appIconButton.toolTip = @"收起为悬浮图标";
    appIconButton.focusRingType = NSFocusRingTypeNone;
    [appIconButton setAccessibilityLabel:@"收起为悬浮图标"];
    [appIconButton.widthAnchor constraintEqualToConstant:28].active = YES;
    [appIconButton.heightAnchor constraintEqualToConstant:28].active = YES;

    NSTextField *title = [self labelWithText:@"CRATEFLOW"
                                        size:13.5
                                      weight:NSFontWeightBold
                                       color:AppTextPrimary()];
    NSTextField *subtitle = [self labelWithText:[NSString stringWithFormat:@"V%@", kAppVersion]
                                           size:9.5
                                         weight:NSFontWeightSemibold
                                          color:AppTextMuted()];
    NSStackView *titles = [self horizontalStackWithViews:@[title, subtitle] spacing:4];
    titles.alignment = NSLayoutAttributeFirstBaseline;

    self.pinButton = [self iconButtonWithSymbol:@"pin.fill"
                                         target:self
                                         action:@selector(togglePin:)
                                        tooltip:@"取消置顶"];
    WindowDragHandleView *dragHandle = [[WindowDragHandleView alloc]
        initWithFrame:NSZeroRect];
    [dragHandle.widthAnchor constraintEqualToConstant:24].active = YES;
    [dragHandle.heightAnchor constraintEqualToConstant:26].active = YES;
    NSButton *settings = [self iconButtonWithSymbol:@"gearshape"
                                             target:self
                                             action:@selector(showSettings:)
                                            tooltip:@"设置"];
    NSButton *help = [self iconButtonWithSymbol:@"questionmark.circle"
                                         target:self
                                         action:@selector(showHelp:)
                                        tooltip:@"使用说明"];
    NSButton *closeButton = [self iconButtonWithSymbol:@"xmark"
                                                target:self
                                                action:@selector(terminateApp:)
                                               tooltip:@"退出"];
    NSStackView *row = [self horizontalStackWithViews:@[
        appIconButton,
        titles,
        FlexibleSpacer(),
        dragHandle,
        self.pinButton,
        settings,
        help,
        closeButton,
    ] spacing:5];
    [self appendFullWidthView:row];
}

- (void)addStatusPanel {
    self.statusDot = [[NSView alloc] initWithFrame:NSZeroRect];
    self.statusDot.translatesAutoresizingMaskIntoConstraints = NO;
    self.statusDot.wantsLayer = YES;
    self.statusDot.layer.cornerRadius = 4.5;
    self.statusDot.layer.backgroundColor = [NSColor systemGrayColor].CGColor;
    [self.statusDot.widthAnchor constraintEqualToConstant:9].active = YES;
    [self.statusDot.heightAnchor constraintEqualToConstant:9].active = YES;

    self.statusSpinner = [[NSProgressIndicator alloc] initWithFrame:NSZeroRect];
    self.statusSpinner.translatesAutoresizingMaskIntoConstraints = NO;
    self.statusSpinner.style = NSProgressIndicatorStyleSpinning;
    self.statusSpinner.controlSize = NSControlSizeSmall;
    self.statusSpinner.displayedWhenStopped = NO;
    [self.statusSpinner.widthAnchor constraintEqualToConstant:14].active = YES;
    [self.statusSpinner.heightAnchor constraintEqualToConstant:14].active = YES;

    NSView *indicatorContainer = [[NSView alloc] initWithFrame:NSZeroRect];
    indicatorContainer.translatesAutoresizingMaskIntoConstraints = NO;
    [indicatorContainer addSubview:self.statusDot];
    [indicatorContainer addSubview:self.statusSpinner];
    [NSLayoutConstraint activateConstraints:@[
        [indicatorContainer.widthAnchor constraintEqualToConstant:16],
        [indicatorContainer.heightAnchor constraintEqualToConstant:16],
        [self.statusDot.centerXAnchor constraintEqualToAnchor:indicatorContainer.centerXAnchor],
        [self.statusDot.centerYAnchor constraintEqualToAnchor:indicatorContainer.centerYAnchor],
        [self.statusSpinner.centerXAnchor constraintEqualToAnchor:indicatorContainer.centerXAnchor],
        [self.statusSpinner.centerYAnchor constraintEqualToAnchor:indicatorContainer.centerYAnchor],
    ]];

    self.statusTitleLabel = [self labelWithText:@"自动整理已关闭"
                                           size:12
                                         weight:NSFontWeightSemibold
                                          color:AppTextPrimary()];
    self.statusDetailLabel = [self labelWithText:@""
                                            size:10
                                          weight:NSFontWeightRegular
                                           color:AppTextSecondary()];
    self.statusDetailLabel.maximumNumberOfLines = 2;
    self.statusDetailLabel.lineBreakMode = NSLineBreakByWordWrapping;
    [self.statusDetailLabel setContentCompressionResistancePriority:NSLayoutPriorityDefaultLow
                                                    forOrientation:NSLayoutConstraintOrientationHorizontal];
    NSStackView *statusText = [self verticalStackWithViews:@[
        self.statusTitleLabel,
        self.statusDetailLabel,
    ] spacing:1];
    [self.statusTitleLabel.widthAnchor constraintEqualToAnchor:statusText.widthAnchor].active = YES;
    [self.statusDetailLabel.widthAnchor constraintEqualToAnchor:statusText.widthAnchor].active = YES;
    [statusText setContentCompressionResistancePriority:NSLayoutPriorityDefaultLow
                                        forOrientation:NSLayoutConstraintOrientationHorizontal];

    self.autoSwitch = [[CrateFlowToggleButton alloc] initWithFrame:NSZeroRect];
    self.autoSwitch.translatesAutoresizingMaskIntoConstraints = NO;
    self.autoSwitch.target = self;
    self.autoSwitch.action = @selector(autoSwitchChanged:);
    self.autoSwitch.focusRingType = NSFocusRingTypeNone;
    self.autoSwitch.state = NSControlStateValueOff;
    self.autoSwitch.toolTip = @"自动转换并整理 Serato 曲库";

    self.autoSwitchLabel = [self labelWithText:@"自动转换"
                                          size:11.5
                                        weight:NSFontWeightMedium
                                         color:AppTextSecondary()];
    NSStackView *switchGroup = [self horizontalStackWithViews:@[
        self.autoSwitchLabel,
        self.autoSwitch,
    ] spacing:6];
    self.autoSwitchPanel = [[PanelView alloc] initWithFrame:NSZeroRect];
    self.autoSwitchPanel.fillColor = [NSColor colorWithWhite:1.0 alpha:0.04];
    self.autoSwitchPanel.strokeColor = [NSColor colorWithWhite:1.0 alpha:0.10];
    [self.autoSwitchPanel addSubview:switchGroup];
    [NSLayoutConstraint activateConstraints:@[
        [switchGroup.leadingAnchor constraintEqualToAnchor:self.autoSwitchPanel.leadingAnchor constant:7],
        [switchGroup.trailingAnchor constraintEqualToAnchor:self.autoSwitchPanel.trailingAnchor constant:-5],
        [switchGroup.topAnchor constraintEqualToAnchor:self.autoSwitchPanel.topAnchor constant:2],
        [switchGroup.bottomAnchor constraintEqualToAnchor:self.autoSwitchPanel.bottomAnchor constant:-2],
    ]];

    NSStackView *row = [self horizontalStackWithViews:@[
        indicatorContainer,
        statusText,
        self.autoSwitchPanel,
    ] spacing:8];
    [row setDistribution:NSStackViewDistributionFill];
    [statusText setContentHuggingPriority:NSLayoutPriorityDefaultLow
                          forOrientation:NSLayoutConstraintOrientationHorizontal];
    PanelView *panel = [self panelWithContent:row];
    [self appendFullWidthView:panel];
}

- (void)addTabControl {
    self.tabControl = [NSSegmentedControl segmentedControlWithLabels:@[@"下一首", @"我的"]
                                                       trackingMode:NSSegmentSwitchTrackingSelectOne
                                                             target:self
                                                             action:@selector(tabChanged:)];
    self.tabControl.translatesAutoresizingMaskIntoConstraints = NO;
    self.tabControl.selectedSegment = 0;
    self.tabControl.controlSize = NSControlSizeRegular;
    self.tabControl.segmentStyle = NSSegmentStyleCapsule;
    self.tabControl.focusRingType = NSFocusRingTypeNone;
    [self appendFullWidthView:self.tabControl];
}

- (BadgeView *)chipWithText:(NSString *)text color:(NSColor *)color {
    NSColor *resolved = color ?: AppTextSecondary();
    return [[BadgeView alloc]
        initWithText:text
                font:[NSFont systemFontOfSize:10.5 weight:NSFontWeightSemibold]
           textColor:resolved
           fillColor:[resolved colorWithAlphaComponent:0.18]];
}

- (void)addNowPlayingPanel {
    self.deckControl = [NSSegmentedControl segmentedControlWithLabels:@[@"D1", @"D2", @"D3", @"D4"]
                                                         trackingMode:NSSegmentSwitchTrackingSelectOne
                                                               target:self
                                                               action:@selector(deckControlChanged:)];
    self.deckControl.translatesAutoresizingMaskIntoConstraints = NO;
    self.deckControl.controlSize = NSControlSizeSmall;
    self.deckControl.segmentStyle = NSSegmentStyleCapsule;
    self.deckControl.focusRingType = NSFocusRingTypeNone;
    self.deckControl.selectedSegment = -1;
    for (NSInteger index = 0; index < 4; index++) {
        [self.deckControl setEnabled:NO forSegment:index];
        [self.deckControl setWidth:22 forSegment:index];
    }
    NSButton *refresh = [self iconButtonWithSymbol:@"arrow.clockwise"
                                            target:self
                                            action:@selector(refreshRecommendationsNow:)
                                           tooltip:@"刷新推荐"];
    self.djSetButton = [[DJSetButton alloc] initWithFrame:NSZeroRect];
    self.djSetButton.target = self;
    self.djSetButton.action = @selector(toggleDJSet:);
    self.djSetButton.toolTip = @"记录本次演出并排除已播放歌曲";
    [self updateDJSetButton];
    NSStackView *top = [self horizontalStackWithViews:@[
        self.deckControl,
        FlexibleSpacer(),
        self.djSetButton,
        refresh,
    ] spacing:6];

    self.nowPlayingCoverView = [[NSImageView alloc] initWithFrame:NSZeroRect];
    self.nowPlayingCoverView.translatesAutoresizingMaskIntoConstraints = NO;
    self.nowPlayingCoverView.wantsLayer = YES;
    self.nowPlayingCoverView.layer.cornerRadius = 6;
    self.nowPlayingCoverView.layer.masksToBounds = YES;
    self.nowPlayingCoverView.layer.backgroundColor =
        [NSColor colorWithWhite:1.0 alpha:0.075].CGColor;
    [self setNowPlayingCoverImage:nil];
    [self.nowPlayingCoverView.widthAnchor constraintEqualToConstant:42].active = YES;
    [self.nowPlayingCoverView.heightAnchor constraintEqualToConstant:42].active = YES;

    self.nowPlayingTitleLabel = [self labelWithText:@"等待 Serato"
                                               size:14.5
                                             weight:NSFontWeightBold
                                              color:AppTextPrimary()];
    self.nowPlayingTitleLabel.alignment = NSTextAlignmentLeft;
    [self.nowPlayingTitleLabel setContentCompressionResistancePriority:NSLayoutPriorityDefaultLow
                                                       forOrientation:NSLayoutConstraintOrientationHorizontal];
    self.nowPlayingKeyLabel = [self chipWithText:@"--" color:[NSColor systemGrayColor]];
    self.nowPlayingBPMLabel = [[BadgeView alloc]
        initWithText:@"-- BPM"
                font:[NSFont monospacedDigitSystemFontOfSize:12.5
                                                      weight:NSFontWeightBold]
           textColor:AppAccentCyan()
           fillColor:[AppAccentCyan() colorWithAlphaComponent:0.18]];
    [self.nowPlayingKeyLabel.widthAnchor constraintEqualToConstant:40].active = YES;
    [self.nowPlayingKeyLabel.heightAnchor constraintEqualToConstant:21].active = YES;
    [self.nowPlayingBPMLabel.widthAnchor constraintEqualToConstant:88].active = YES;
    [self.nowPlayingBPMLabel.heightAnchor constraintEqualToConstant:25].active = YES;
    NSStackView *titleRow = [self horizontalStackWithViews:@[
        self.nowPlayingTitleLabel,
        FlexibleSpacer(),
        self.nowPlayingKeyLabel,
        self.nowPlayingBPMLabel,
    ] spacing:6];
    self.nowPlayingMetaLabel = [self labelWithText:@""
                                              size:10.5
                                            weight:NSFontWeightMedium
                                             color:AppTextSecondary()];
    self.nowPlayingMetaLabel.alignment = NSTextAlignmentLeft;
    [self.nowPlayingMetaLabel setContentCompressionResistancePriority:NSLayoutPriorityDefaultLow
                                                       forOrientation:NSLayoutConstraintOrientationHorizontal];
    self.nowPlayingPlayCountLabel = [self labelWithText:@""
                                                   size:10
                                                 weight:NSFontWeightMedium
                                                  color:AppTextMuted()];
    self.nowPlayingPlayCountLabel.alignment = NSTextAlignmentRight;
    self.nowPlayingPlayCountLabel.hidden = YES;
    [self.nowPlayingPlayCountLabel setContentHuggingPriority:NSLayoutPriorityRequired
                                              forOrientation:NSLayoutConstraintOrientationHorizontal];
    NSStackView *metaRow = [self horizontalStackWithViews:@[
        self.nowPlayingMetaLabel,
        FlexibleSpacer(),
        self.nowPlayingPlayCountLabel,
    ] spacing:6];

    NSStackView *content = [self verticalStackWithViews:@[
        top,
        titleRow,
        metaRow,
    ] spacing:4];
    [content setContentHuggingPriority:NSLayoutPriorityDefaultLow
                        forOrientation:NSLayoutConstraintOrientationHorizontal];
    [top.widthAnchor constraintEqualToAnchor:content.widthAnchor].active = YES;
    [titleRow.widthAnchor constraintEqualToAnchor:content.widthAnchor].active = YES;
    [metaRow.widthAnchor constraintEqualToAnchor:content.widthAnchor].active = YES;

    NSStackView *main = [self horizontalStackWithViews:@[
        self.nowPlayingCoverView,
        content,
    ] spacing:10];
    [main setAlignment:NSLayoutAttributeTop];
    PanelView *panel = [self panelWithContent:main];
    [self appendRecommendationView:panel];
}

- (void)addRecommendationsSection {
    [self addNowPlayingPanel];

    self.recommendationModeControl = [NSSegmentedControl
        segmentedControlWithLabels:@[@"BPM 递增", @"同 BPM 平替", @"新歌"]
                      trackingMode:NSSegmentSwitchTrackingSelectOne
                            target:self
                            action:@selector(recommendationModeChanged:)];
    self.recommendationModeControl.translatesAutoresizingMaskIntoConstraints = NO;
    self.recommendationModeControl.controlSize = NSControlSizeSmall;
    self.recommendationModeControl.segmentStyle = NSSegmentStyleCapsule;
    self.recommendationModeControl.focusRingType = NSFocusRingTypeNone;
    self.recommendationModeControl.font =
        [NSFont systemFontOfSize:11.0 weight:NSFontWeightSemibold];
    self.recommendationModeControl.selectedSegment =
        [self.recommendationMode isEqualToString:@"same"]
            ? 1 : ([self.recommendationMode isEqualToString:@"discovery"] ? 2 : 0);
    [self.recommendationModeControl setWidth:74 forSegment:0];
    [self.recommendationModeControl setWidth:82 forSegment:1];
    [self.recommendationModeControl setWidth:46 forSegment:2];

    self.recommendationRangeLabel = [self labelWithText:@"--"
                                                  size:10.5
                                                weight:NSFontWeightSemibold
                                                 color:AppAccentCyan()];
    self.recommendationRangeLabel.alignment = NSTextAlignmentRight;
    [self.recommendationRangeLabel setContentHuggingPriority:NSLayoutPriorityRequired
                                           forOrientation:NSLayoutConstraintOrientationHorizontal];
    NSStackView *sectionRow = [self horizontalStackWithViews:@[
        self.recommendationModeControl,
        FlexibleSpacer(),
        self.recommendationRangeLabel,
    ] spacing:6];
    [self appendRecommendationView:sectionRow];

    self.recommendationsScrollView = [[NSScrollView alloc] initWithFrame:NSZeroRect];
    self.recommendationsScrollView.translatesAutoresizingMaskIntoConstraints = NO;
    self.recommendationsScrollView.hasVerticalScroller = YES;
    self.recommendationsScrollView.autohidesScrollers = YES;
    self.recommendationsScrollView.scrollerStyle = NSScrollerStyleOverlay;
    self.recommendationsScrollView.drawsBackground = NO;
    self.recommendationsScrollView.borderType = NSNoBorder;

    NSView *document = [[FlippedView alloc]
        initWithFrame:NSMakeRect(0, 0, kExpandedPanelWidth - 20, 196)];
    document.translatesAutoresizingMaskIntoConstraints = NO;
    self.recommendationListStack = [self verticalStackWithViews:@[] spacing:3];
    [document addSubview:self.recommendationListStack];
    self.recommendationsScrollView.documentView = document;
    [NSLayoutConstraint activateConstraints:@[
        [document.widthAnchor constraintEqualToAnchor:self.recommendationsScrollView.contentView.widthAnchor],
        [self.recommendationListStack.leadingAnchor constraintEqualToAnchor:document.leadingAnchor],
        [self.recommendationListStack.trailingAnchor constraintEqualToAnchor:document.trailingAnchor],
        [self.recommendationListStack.topAnchor constraintEqualToAnchor:document.topAnchor],
        [self.recommendationListStack.bottomAnchor constraintEqualToAnchor:document.bottomAnchor],
    ]];
    self.recommendationEmptyLabel = [self labelWithText:@"暂无推荐"
                                                   size:11.5
                                                 weight:NSFontWeightRegular
                                                  color:[NSColor tertiaryLabelColor]];
    [self.recommendationListStack addArrangedSubview:self.recommendationEmptyLabel];

    self.recommendationListContainer = [[NSView alloc] initWithFrame:NSZeroRect];
    self.recommendationListContainer.translatesAutoresizingMaskIntoConstraints = NO;
    [self.recommendationListContainer addSubview:self.recommendationsScrollView];
    [NSLayoutConstraint activateConstraints:@[
        [self.recommendationsScrollView.leadingAnchor constraintEqualToAnchor:self.recommendationListContainer.leadingAnchor],
        [self.recommendationsScrollView.trailingAnchor constraintEqualToAnchor:self.recommendationListContainer.trailingAnchor],
        [self.recommendationsScrollView.topAnchor constraintEqualToAnchor:self.recommendationListContainer.topAnchor],
        [self.recommendationsScrollView.bottomAnchor constraintEqualToAnchor:self.recommendationListContainer.bottomAnchor],
        [self.recommendationListContainer.heightAnchor constraintEqualToConstant:196],
    ]];
    [self appendRecommendationView:self.recommendationListContainer];
}

- (void)addDiscoverySection {
    self.discoverySourceLabel = [self labelWithText:@"等待 Serato D2 歌曲"
                                               size:10.5
                                             weight:NSFontWeightMedium
                                              color:AppTextMuted()];

    self.discoveryScrollView = [[NSScrollView alloc] initWithFrame:NSZeroRect];
    self.discoveryScrollView.translatesAutoresizingMaskIntoConstraints = NO;
    self.discoveryScrollView.hasVerticalScroller = YES;
    self.discoveryScrollView.autohidesScrollers = YES;
    self.discoveryScrollView.scrollerStyle = NSScrollerStyleOverlay;
    self.discoveryScrollView.drawsBackground = NO;
    self.discoveryScrollView.borderType = NSNoBorder;

    NSView *document = [[FlippedView alloc]
        initWithFrame:NSMakeRect(0, 0, kExpandedPanelWidth - 20, 176)];
    document.translatesAutoresizingMaskIntoConstraints = NO;
    self.discoveryListStack = [self verticalStackWithViews:@[] spacing:4];
    [document addSubview:self.discoveryListStack];
    self.discoveryScrollView.documentView = document;
    [NSLayoutConstraint activateConstraints:@[
        [document.widthAnchor constraintEqualToAnchor:self.discoveryScrollView.contentView.widthAnchor],
        [self.discoveryListStack.leadingAnchor constraintEqualToAnchor:document.leadingAnchor],
        [self.discoveryListStack.trailingAnchor constraintEqualToAnchor:document.trailingAnchor],
        [self.discoveryListStack.topAnchor constraintEqualToAnchor:document.topAnchor],
        [self.discoveryListStack.bottomAnchor constraintEqualToAnchor:document.bottomAnchor],
    ]];

    self.discoveryHintLabel = [self labelWithText:@"等待 Serato D2 歌曲"
                                             size:11.5
                                           weight:NSFontWeightRegular
                                            color:[NSColor tertiaryLabelColor]];
    self.discoveryHintLabel.maximumNumberOfLines = 2;
    self.discoveryHintLabel.lineBreakMode = NSLineBreakByWordWrapping;
    [self.discoveryListStack addArrangedSubview:self.discoveryHintLabel];
    [self.discoveryHintLabel.widthAnchor constraintEqualToAnchor:self.discoveryListStack.widthAnchor].active = YES;

    self.discoveryScrollView.hidden = YES;
    [self.recommendationListContainer addSubview:self.discoveryScrollView];
    [NSLayoutConstraint activateConstraints:@[
        [self.discoveryScrollView.leadingAnchor constraintEqualToAnchor:self.recommendationListContainer.leadingAnchor],
        [self.discoveryScrollView.trailingAnchor constraintEqualToAnchor:self.recommendationListContainer.trailingAnchor],
        [self.discoveryScrollView.topAnchor constraintEqualToAnchor:self.recommendationListContainer.topAnchor],
        [self.discoveryScrollView.bottomAnchor constraintEqualToAnchor:self.recommendationListContainer.bottomAnchor],
    ]];
}

- (void)addBeatgridPanel {
    NSView *icon = [self iconTileNamed:@"waveform" color:[NSColor systemPinkColor]];
    NSTextField *title = [self labelWithText:@"变速 Beatgrid"
                                        size:14
                                      weight:NSFontWeightSemibold
                                       color:[NSColor labelColor]];
    NSTextField *subtitle = [self labelWithText:@"动态 BPM"
                                           size:10.5
                                         weight:NSFontWeightRegular
                                          color:[NSColor secondaryLabelColor]];
    NSStackView *titles = [self verticalStackWithViews:@[title, subtitle] spacing:1];
    self.beatgridButton = [self actionButtonWithTitle:@"分析当前曲目"
                                                symbol:@"waveform"
                                                target:self
                                                action:@selector(runBeatgridForCurrentTrack:)];
    self.beatgridButton.enabled = NO;
    NSStackView *header = [self horizontalStackWithViews:@[
        icon,
        titles,
        FlexibleSpacer(),
        self.beatgridButton,
    ] spacing:10];
    self.beatgridResultLabel = [self labelWithText:@"未分析"
                                              size:10.5
                                            weight:NSFontWeightRegular
                                             color:[NSColor tertiaryLabelColor]];
    self.beatgridResultLabel.maximumNumberOfLines = 2;
    self.beatgridResultLabel.lineBreakMode = NSLineBreakByWordWrapping;
    NSStackView *content = [self verticalStackWithViews:@[
        header,
        self.beatgridResultLabel,
    ] spacing:7];
    [header.widthAnchor constraintEqualToAnchor:content.widthAnchor].active = YES;
    [self.beatgridResultLabel.widthAnchor constraintEqualToAnchor:content.widthAnchor].active = YES;
    PanelView *panel = [self panelWithContent:content];
    [self appendToolsView:panel];
}

- (void)addVariableTempoPanel {
    NSView *icon = [self iconTileNamed:@"speedometer"
                                 color:[NSColor systemOrangeColor]];
    NSTextField *title = [self labelWithText:@"变速歌曲"
                                        size:14
                                      weight:NSFontWeightSemibold
                                       color:[NSColor labelColor]];
    self.variableSummaryLabel = [self labelWithText:@"尚未扫描"
                                                size:10.5
                                              weight:NSFontWeightRegular
                                               color:[NSColor secondaryLabelColor]];
    self.variableSummaryLabel.maximumNumberOfLines = 2;
    self.variableSummaryLabel.lineBreakMode = NSLineBreakByWordWrapping;
    self.variableSummaryLabel.preferredMaxLayoutWidth = 150.0;
    [self.variableSummaryLabel setContentCompressionResistancePriority:NSLayoutPriorityDefaultLow
                                                      forOrientation:NSLayoutConstraintOrientationHorizontal];
    NSStackView *titles = [self verticalStackWithViews:@[
        title,
        self.variableSummaryLabel,
    ] spacing:1];
    self.variableReportButton = [self actionButtonWithTitle:@"打开清单"
                                                     symbol:@"doc.text"
                                                     target:self
                                                     action:@selector(openVariableReport:)];
    self.variableReportButton.enabled = NO;
    NSStackView *header = [self horizontalStackWithViews:@[
        icon,
        titles,
        FlexibleSpacer(),
        self.variableReportButton,
    ] spacing:10];
    PanelView *panel = [self panelWithContent:header];
    [self appendToolsView:panel];
}

- (void)tabChanged:(NSSegmentedControl *)sender {
    [self showTabAtIndex:sender.selectedSegment];
}

- (void)showTabAtIndex:(NSInteger)selected {
    NSView *nextView = selected == 1 ? self.toolsTabView : self.recommendationsTabView;
    if (!nextView || nextView == self.activeTabView) {
        return;
    }
    if (self.activeTabConstraints.count > 0) {
        [NSLayoutConstraint deactivateConstraints:self.activeTabConstraints];
        self.activeTabConstraints = @[];
    }
    [self.activeTabView removeFromSuperview];
    self.activeTabView = nextView;
    [self.tabContainer addSubview:nextView];
    NSArray<NSLayoutConstraint *> *constraints = @[
        [nextView.leadingAnchor constraintEqualToAnchor:self.tabContainer.leadingAnchor],
        [nextView.trailingAnchor constraintEqualToAnchor:self.tabContainer.trailingAnchor],
        [nextView.topAnchor constraintEqualToAnchor:self.tabContainer.topAnchor],
        [nextView.bottomAnchor constraintEqualToAnchor:self.tabContainer.bottomAnchor],
    ];
    self.activeTabConstraints = constraints;
    [NSLayoutConstraint activateConstraints:constraints];
    [self.tabContainer layoutSubtreeIfNeeded];
    [self scrollContentToTop];
    [self refreshVisibleToolsPanels];
    dispatch_async(dispatch_get_main_queue(), ^{
        [self scrollContentToTop];
    });
}

- (void)refreshVisibleToolsPanels {
    if (!self.panelExpanded || self.tabControl.selectedSegment != 1) {
        return;
    }
    NSTimeInterval now = Uptime();
    if (now - self.lastTaskCenterRefresh >= 2.0) {
        [self refreshTaskCenter];
        [self refreshCalibrationSummary];
        [self refreshBeatgridQualitySummary];
        [self refreshSessionSummary];
    }
    if (now - self.lastStorageRefresh >= 30.0) {
        [self refreshStorageReport];
    }
    if (now - self.lastVariableRefresh >= 30.0) {
        [self refreshVariableTempoSummary];
    }
}

- (void)scrollContentToTop {
    [self.window.contentView layoutSubtreeIfNeeded];
    [self.documentView layoutSubtreeIfNeeded];
    NSRect clip = self.scrollView.contentView.bounds;
    NSPoint top = NSMakePoint(0, MAX(0, NSMaxY(self.documentView.bounds) - clip.size.height));
    [self.scrollView.contentView scrollToPoint:top];
    [self.scrollView reflectScrolledClipView:self.scrollView.contentView];
}

- (void)togglePin:(id)sender {
    self.pinned = !self.pinned;
    self.window.level = self.pinned ? NSFloatingWindowLevel : NSNormalWindowLevel;
    [self updatePinButton];
    [self showToast:self.pinned ? @"已置顶" : @"已取消置顶"];
}

- (void)updatePinButton {
    NSString *symbol = self.pinned ? @"pin.fill" : @"pin";
    NSImage *image = [NSImage imageWithSystemSymbolName:symbol
                                accessibilityDescription:@"置顶"];
    self.pinButton.image = [image imageWithSymbolConfiguration:
        [NSImageSymbolConfiguration configurationWithPointSize:12 weight:NSFontWeightSemibold]];
    self.pinButton.toolTip = self.pinned ? @"取消置顶" : @"置顶";
    self.pinButton.contentTintColor = self.pinned
        ? [NSColor colorWithCalibratedRed:0.10 green:0.85 blue:0.95 alpha:1.0]
        : [NSColor secondaryLabelColor];
}

- (void)showToast:(NSString *)text {
    self.toastLabel.stringValue = text ?: @"";
    self.toastOverlay.hidden = text.length == 0;
    self.toastGeneration += 1;
    NSInteger generation = self.toastGeneration;
    __weak AppDelegate *weakSelf = self;
    dispatch_after(
        dispatch_time(DISPATCH_TIME_NOW, (int64_t)(1.6 * NSEC_PER_SEC)),
        dispatch_get_main_queue(),
        ^{
            AppDelegate *strongSelf = weakSelf;
            if (!strongSelf || strongSelf.toastGeneration != generation) {
                return;
            }
            strongSelf.toastOverlay.hidden = YES;
        }
    );
}

- (void)addToastOverlay {
    PanelView *toast = [[PanelView alloc] initWithFrame:NSZeroRect];
    toast.fillColor =
        [NSColor colorWithCalibratedRed:0.075 green:0.095 blue:0.14 alpha:0.98];
    toast.strokeColor = [NSColor colorWithWhite:1.0 alpha:0.18];
    toast.hidden = YES;

    self.toastLabel = [self labelWithText:@""
                                     size:11
                                   weight:NSFontWeightMedium
                                    color:[NSColor labelColor]];
    self.toastLabel.alignment = NSTextAlignmentCenter;
    [toast addSubview:self.toastLabel];
    [NSLayoutConstraint activateConstraints:@[
        [self.toastLabel.leadingAnchor constraintEqualToAnchor:toast.leadingAnchor constant:12],
        [self.toastLabel.trailingAnchor constraintEqualToAnchor:toast.trailingAnchor constant:-12],
        [self.toastLabel.topAnchor constraintEqualToAnchor:toast.topAnchor constant:4],
        [self.toastLabel.bottomAnchor constraintEqualToAnchor:toast.bottomAnchor constant:-4],
    ]];

    [self.rootView addSubview:toast];
    self.toastOverlay = toast;
    [NSLayoutConstraint activateConstraints:@[
        [toast.centerXAnchor constraintEqualToAnchor:self.rootView.centerXAnchor],
        [toast.bottomAnchor constraintEqualToAnchor:self.rootView.bottomAnchor constant:-12],
        [toast.heightAnchor constraintGreaterThanOrEqualToConstant:26],
    ]];
}

- (void)refreshVariableTempoSummary {
    self.lastVariableRefresh = Uptime();
    NSDictionary *progress = [self readJSON:ProjectPath(@"state/tempo_scan_progress.json")];
    NSDictionary *payload = [self readJSON:ProjectPath(@"state/variable_tracks.json")];
    NSString *reportPath = ProjectPath(@"state/variable_tracks.txt");
    BOOL reportExists = [[NSFileManager defaultManager] fileExistsAtPath:reportPath];
    self.variableReportButton.enabled = reportExists;
    if ([progress[@"running"] boolValue]) {
        NSInteger processed = [progress[@"processed"] integerValue];
        NSInteger total = [progress[@"total"] integerValue];
        NSInteger found = [progress[@"variable_count"] integerValue];
        self.variableSummaryLabel.stringValue = [NSString stringWithFormat:
            @"正在扫描 %@/%@ · 已发现 %@ 首",
            IntegerText(processed),
            IntegerText(total),
            IntegerText(found)];
        return;
    }
    NSInteger count = payload.count > 0
        ? [payload[@"count"] integerValue]
        : [payload[@"tracks"] count];
    if (payload.count > 0) {
        self.variableSummaryLabel.stringValue = [NSString stringWithFormat:
            @"已识别 %@ 首 · 推荐使用变速后 BPM",
            IntegerText(count)];
    } else {
        self.variableSummaryLabel.stringValue = @"尚未扫描";
    }
}

- (void)openVariableReport:(id)sender {
    NSString *path = ProjectPath(@"state/variable_tracks.txt");
    if (![[NSFileManager defaultManager] fileExistsAtPath:path]) {
        [self showAlert:@"还没有变速歌曲清单"
             informative:@"请先运行 variable_tempo.py 完成曲库扫描。"];
        return;
    }
    [[NSWorkspace sharedWorkspace]
        openURL:[NSURL fileURLWithPath:path]];
}

- (void)refreshRecommendationsNow:(id)sender {
    [self writeJSON:ProjectPath(@"state/recommendation_refresh.json")
              value:@{@"requested_at": @([[NSDate date] timeIntervalSince1970])}];
    self.lastRecommendationTimestamp = 0;
    self.lastRecommendationSignature = @"";
    [self refreshRecommendations];
}

- (NSString *)eventDateStringFromDate:(NSDate *)date {
    NSDateFormatter *formatter = [[NSDateFormatter alloc] init];
    formatter.locale = [NSLocale localeWithLocaleIdentifier:@"en_US_POSIX"];
    formatter.dateFormat = @"yyyy-MM-dd";
    return [formatter stringFromDate:date ?: [NSDate date]];
}

- (NSTextField *)promptLabelWithText:(NSString *)text frame:(NSRect)frame {
    NSTextField *label = [NSTextField labelWithString:text];
    label.frame = frame;
    label.font = [NSFont systemFontOfSize:12 weight:NSFontWeightMedium];
    label.textColor = [NSColor secondaryLabelColor];
    label.alignment = NSTextAlignmentRight;
    return label;
}

- (NSDate *)dateFromEventDateString:(NSString *)string {
    if (![string isKindOfClass:[NSString class]] || string.length == 0) {
        return nil;
    }
    NSDateFormatter *formatter = [[NSDateFormatter alloc] init];
    formatter.locale = [NSLocale localeWithLocaleIdentifier:@"en_US_POSIX"];
    formatter.dateFormat = @"yyyy-MM-dd";
    return [formatter dateFromString:string];
}

- (NSString *)suggestedSessionNameForDate:(NSDate *)date {
    NSDateFormatter *formatter = [[NSDateFormatter alloc] init];
    formatter.locale = [NSLocale localeWithLocaleIdentifier:@"zh_CN"];
    formatter.dateFormat = @"M月d日 演出";
    return [formatter stringFromDate:date ?: [NSDate date]];
}

- (NSDate *)dayOnlyDate:(NSDate *)date {
    NSCalendar *calendar = [NSCalendar currentCalendar];
    NSDateComponents *components = [calendar components:
        NSCalendarUnitYear | NSCalendarUnitMonth | NSCalendarUnitDay
                                               fromDate:date ?: [NSDate date]];
    return [calendar dateFromComponents:components] ?: (date ?: [NSDate date]);
}

- (BOOL)presentSessionMetaPromptWithTitle:(NSString *)title
                              informative:(NSString *)informative
                             confirmTitle:(NSString *)confirmTitle
                              defaultName:(NSString *)defaultName
                              defaultDate:(NSDate *)defaultDate
                             defaultVenue:(NSString *)defaultVenue
                                     name:(NSString **)nameOut
                                     date:(NSDate **)dateOut
                                    venue:(NSString **)venueOut {
    NSCalendar *calendar = [NSCalendar currentCalendar];
    NSDate *dayOnly = [self dayOnlyDate:defaultDate];
    NSString *suggestedName = defaultName.length > 0
        ? defaultName
        : [self suggestedSessionNameForDate:dayOnly];
    NSString *initialVenue = [defaultVenue isKindOfClass:[NSString class]] ? defaultVenue : @"";

    NSView *accessory = [[NSView alloc] initWithFrame:NSMakeRect(0, 0, 400, 112)];
    [accessory addSubview:[self promptLabelWithText:@"演出名称"
                                              frame:NSMakeRect(0, 84, 62, 18)]];
    NSTextField *nameField = [[NSTextField alloc] initWithFrame:NSMakeRect(72, 80, 324, 24)];
    nameField.stringValue = suggestedName;
    nameField.placeholderString = @"例如：跨年夜 / 周末派对";
    [accessory addSubview:nameField];

    [accessory addSubview:[self promptLabelWithText:@"演出日期"
                                              frame:NSMakeRect(0, 50, 62, 18)]];
    NSDatePicker *datePicker = [[NSDatePicker alloc] initWithFrame:NSMakeRect(72, 46, 150, 24)];
    datePicker.datePickerStyle = NSDatePickerStyleTextFieldAndStepper;
    datePicker.datePickerElements = NSDatePickerElementFlagYearMonthDay;
    datePicker.locale = [NSLocale localeWithLocaleIdentifier:@"zh_CN"];
    datePicker.calendar = calendar;
    datePicker.dateValue = dayOnly;
    [accessory addSubview:datePicker];

    [accessory addSubview:[self promptLabelWithText:@"演出地点"
                                              frame:NSMakeRect(0, 16, 62, 18)]];
    NSTextField *venueField = [[NSTextField alloc] initWithFrame:NSMakeRect(72, 12, 324, 24)];
    venueField.placeholderString = @"选填，例如：XX 酒吧 / 音乐节";
    venueField.stringValue = initialVenue;
    [accessory addSubview:venueField];

    NSAlert *alert = [[NSAlert alloc] init];
    alert.messageText = title ?: @"";
    alert.informativeText = informative ?: @"";
    [alert addButtonWithTitle:confirmTitle ?: @"保存"];
    [alert addButtonWithTitle:@"取消"];
    alert.accessoryView = accessory;
    [alert.window setInitialFirstResponder:nameField];
    NSModalResponse response = RunAlertPreservingFrontmostApplicationResponse(alert);
    if (response != NSAlertFirstButtonReturn) {
        return NO;
    }
    NSCharacterSet *trimSet = [NSCharacterSet whitespaceAndNewlineCharacterSet];
    NSString *name = [nameField.stringValue stringByTrimmingCharactersInSet:trimSet];
    if (name.length == 0) {
        name = suggestedName;
    }
    NSString *venue = [venueField.stringValue stringByTrimmingCharactersInSet:trimSet];
    if (nameOut) *nameOut = name;
    if (dateOut) *dateOut = datePicker.dateValue;
    if (venueOut) *venueOut = venue;
    return YES;
}

- (BOOL)presentEndSessionPromptWithName:(NSString **)nameOut
                                   date:(NSDate **)dateOut
                                  venue:(NSString **)venueOut {
    NSDictionary *djSet = [self.recommendationPayload[@"dj_set"] isKindOfClass:[NSDictionary class]]
        ? self.recommendationPayload[@"dj_set"] : @{};
    double startedAt = [djSet[@"started_at"] doubleValue];
    NSDate *defaultDate = startedAt > 0
        ? [NSDate dateWithTimeIntervalSince1970:startedAt]
        : [NSDate date];
    return [self presentSessionMetaPromptWithTitle:@"结束本次演出"
        informative:@"给这场演出起个名字并确认日期，地点可以选填，之后可在「演出历史」里回看。"
        confirmTitle:@"保存并结束"
        defaultName:nil
        defaultDate:defaultDate
        defaultVenue:nil
        name:nameOut
        date:dateOut
        venue:venueOut];
}

- (void)toggleDJSet:(id)sender {
    if (self.djSetInFlight) {
        return;
    }
    NSArray<NSString *> *arguments = @[self.djSetActive ? @"stop" : @"start"];
    if (self.djSetActive) {
        NSString *name = nil;
        NSString *venue = nil;
        NSDate *date = nil;
        if (![self presentEndSessionPromptWithName:&name date:&date venue:&venue]) {
            return;
        }
        arguments = @[
            @"stop",
            @"--name", name ?: @"",
            @"--date", [self eventDateStringFromDate:date],
            @"--venue", venue ?: @"",
        ];
    }
    self.djSetInFlight = YES;
    self.djSetButton.enabled = NO;
    __weak AppDelegate *weakSelf = self;
    dispatch_async(self.workerQueue, ^{
        AppDelegate *strongSelf = weakSelf;
        if (!strongSelf) return;
        NSString *output = nil;
        NSString *error = nil;
        NSInteger code = [strongSelf runPythonScript:ProjectPath(@"dj_session.py")
                                           arguments:arguments
                                              output:&output
                                               error:&error];
        NSDictionary *payload = [strongSelf dictionaryFromOutput:output];
        dispatch_async(dispatch_get_main_queue(), ^{
            AppDelegate *mainSelf = weakSelf;
            if (!mainSelf) return;
            mainSelf.djSetInFlight = NO;
            if (code != 0 || ![payload[@"ok"] boolValue]) {
                mainSelf.djSetButton.enabled = YES;
                [mainSelf showToast:@"无法更新本次演出状态"];
                return;
            }
            [mainSelf applyDJSetStatus:payload];
            mainSelf.djSetButton.enabled = YES;
            [mainSelf refreshRecommendationsNow:nil];
            if ([payload[@"active"] boolValue]) {
                [mainSelf showToast:@"本次演出已开始"];
            } else {
                NSInteger transitions =
                    [payload[@"last_session_transition_count"] integerValue];
                NSDictionary *meta = [payload[@"last_session_meta"] isKindOfClass:[NSDictionary class]]
                    ? payload[@"last_session_meta"] : @{};
                NSString *sessionName = [meta[@"name"] isKindOfClass:[NSString class]]
                    ? meta[@"name"] : @"";
                if (sessionName.length > 0) {
                    [mainSelf showToast:
                        [NSString stringWithFormat:@"已保存「%@」· 学习 %ld 次接歌",
                         sessionName, (long)transitions]];
                } else {
                    [mainSelf showToast:
                        [NSString stringWithFormat:@"本次演出已结束 · 学习 %ld 次接歌",
                         (long)transitions]];
                }
            }
        });
    });
}

- (void)applyDJSetStatus:(NSDictionary *)status {
    if (![status isKindOfClass:[NSDictionary class]]) {
        return;
    }
    if (status[@"active"] != nil) {
        self.djSetActive = [status[@"active"] boolValue];
    }
    if (status[@"played_count"] != nil) {
        self.djSetPlayedCount = [status[@"played_count"] integerValue];
    }
    if (status[@"learned_sessions"] != nil) {
        self.djSetLearnedSessions = [status[@"learned_sessions"] integerValue];
    }
    if (status[@"learned_transitions"] != nil) {
        self.djSetLearnedTransitions = [status[@"learned_transitions"] integerValue];
    }
    [self updateDJSetButton];
}

- (void)updateDJSetButton {
    if (!self.djSetButton) {
        return;
    }
    self.djSetButton.sessionActive = self.djSetActive;
    self.djSetButton.toolTip = self.djSetActive
        ? [NSString stringWithFormat:@"本次演出已记录 %ld 首",
           (long)self.djSetPlayedCount]
        : (self.djSetLearnedSessions > 0
            ? [NSString stringWithFormat:@"已学习 %ld 场 · %ld 次接歌",
               (long)self.djSetLearnedSessions,
               (long)self.djSetLearnedTransitions]
            : @"记录本次演出并排除已播放歌曲");
}

- (void)downloadDiscoverySong:(NSButton *)sender {
    if (!ConfiguredDiscoveryEnabled()) {
        [self showAlert:@"新歌发现已关闭"
             informative:@"请先在右上角设置中启用网易云新歌推荐与下载。"];
        return;
    }
    NSArray *items = [self.discoveryPayload[@"suggestions"] isKindOfClass:[NSArray class]]
        ? self.discoveryPayload[@"suggestions"] : @[];
    NSInteger index = sender.tag;
    if (index < 0 || index >= (NSInteger)items.count) {
        return;
    }
    NSDictionary *item = [items[index] isKindOfClass:[NSDictionary class]]
        ? items[index] : @{};
    NSString *status = [item[@"status"] isKindOfClass:[NSString class]]
        ? item[@"status"] : @"";
    if ([status isEqualToString:@"downloading"]
        || [status isEqualToString:@"converting"]
        || [status isEqualToString:@"ready"]) {
        return;
    }
    NSString *songId = [item[@"song_id"] isKindOfClass:[NSString class]]
        ? item[@"song_id"] : @"";
    if (songId.length == 0) {
        return;
    }
    sender.enabled = NO;
    __weak AppDelegate *weakSelf = self;
    dispatch_async(self.discoveryQueue, ^{
        AppDelegate *strongSelf = weakSelf;
        if (!strongSelf) return;
        NSString *output = nil;
        NSString *error = nil;
        NSInteger code = [strongSelf runPythonScript:ProjectPath(@"netease_discovery.py")
                                           arguments:@[@"download", @"--song-id", songId]
                                              output:&output
                                               error:&error];
        NSDictionary *payload = [strongSelf dictionaryFromOutput:output];
        dispatch_async(dispatch_get_main_queue(), ^{
            AppDelegate *mainSelf = weakSelf;
            if (!mainSelf) return;
            mainSelf.discoveryUpdatedAt = 0;
            [mainSelf refreshDiscovery];
            if (code != 0 || ![payload[@"ok"] boolValue]) {
                NSString *message = [payload[@"error"] isKindOfClass:[NSString class]]
                    ? payload[@"error"] : @"下载失败";
                [mainSelf showToast:message];
                return;
            }
            if ([payload[@"status"] isEqualToString:@"ready"]) {
                [mainSelf showToast:[NSString stringWithFormat:@"已保存到 %@ · 可拖动",
                                     ConfiguredCrateName()]];
            } else {
                [mainSelf showToast:[NSString stringWithFormat:@"已开始保存到 %@",
                                     ConfiguredCrateName()]];
            }
        });
    });
}

- (NSString *)loadRecommendationMode {
    NSDictionary *payload = [self readJSON:ProjectPath(@"state/recommendation_view.json")];
    NSString *mode = [payload[@"mode"] isKindOfClass:[NSString class]]
        ? payload[@"mode"] : @"ramp";
    if ([mode isEqualToString:@"same"] || [mode isEqualToString:@"discovery"]) {
        return mode;
    }
    return @"ramp";
}

- (void)saveRecommendationMode {
    [self writeJSON:ProjectPath(@"state/recommendation_view.json")
              value:@{@"mode": self.recommendationMode ?: @"ramp"}];
}

- (void)recommendationModeChanged:(NSSegmentedControl *)sender {
    NSString *mode = sender.selectedSegment == 1
        ? @"same"
        : (sender.selectedSegment == 2 ? @"discovery" : @"ramp");
    if ([mode isEqualToString:self.recommendationMode]) {
        return;
    }
    self.recommendationMode = mode;
    [self saveRecommendationMode];
    if ([mode isEqualToString:@"discovery"]) {
        self.recommendationsScrollView.hidden = YES;
        self.discoveryScrollView.hidden = NO;
        if (!ConfiguredDiscoveryEnabled()) {
            self.recommendationRangeLabel.stringValue = @"已关闭";
            self.recommendationRangeLabel.textColor = AppTextMuted();
            [self clearListStack:self.discoveryListStack
                      withMessage:@"新歌发现已在右上角设置中关闭"];
        } else {
            self.discoveryUpdatedAt = 0;
            [self refreshDiscovery];
            NSInteger count = [self.discoveryPayload[@"suggestions"] count];
            self.recommendationRangeLabel.stringValue = count > 0
                ? [NSString stringWithFormat:@"%@ 首新歌", IntegerText(count)]
                : @"等待歌曲";
            self.recommendationRangeLabel.textColor = AppAccentCyan();
        }
        return;
    }
    self.recommendationsScrollView.hidden = NO;
    self.discoveryScrollView.hidden = YES;
    self.lastRecommendationSignature = @"";
    [self renderSelectedDeck];
    NSString *payloadMode = self.recommendationPayload[@"recommendation_mode"];
    if (![payloadMode isEqualToString:@"both"]
        && ![payloadMode isEqualToString:mode]) {
        [self refreshRecommendationsNow:nil];
    }
}

- (void)deckControlChanged:(NSSegmentedControl *)sender {
    if (sender.selectedSegment < 0) {
        return;
    }
    self.selectedDeck = sender.selectedSegment + 1;
    self.manualDeckSelection = YES;
    [self renderSelectedDeck];
}

- (void)addSeratoPanel {
    NSView *icon = [self iconTileNamed:@"music.note.list" color:[NSColor systemBlueColor]];
    NSTextField *title = [self panelTitleLabel:@"Serato 曲库"];
    self.seratoSummaryLabel = [self panelSubtitleLabel:@"正在统计…"];
    NSStackView *titles = [self panelTitlesStackWithViews:@[title, self.seratoSummaryLabel] spacing:2];
    NSButton *open = [self iconButtonWithSymbol:@"folder"
                                         target:self
                                         action:@selector(openSeratoOutput:)
                                        tooltip:@"在访达中打开新歌目录"];
    NSStackView *header = [self horizontalStackWithViews:@[icon, titles, FlexibleSpacer(), open] spacing:8];

    self.seratoFolderStack = [self verticalStackWithViews:@[] spacing:4];
    self.seratoOfflineLabel = [self labelWithText:@""
                                             size:11
                                           weight:NSFontWeightRegular
                                            color:AppTextMuted()];
    self.seratoOfflineLabel.hidden = YES;

    NSStackView *content = [self verticalStackWithViews:@[
        header,
        self.seratoFolderStack,
        self.seratoOfflineLabel,
    ] spacing:8];
    [header.widthAnchor constraintEqualToAnchor:content.widthAnchor].active = YES;
    [self.seratoFolderStack.widthAnchor constraintEqualToAnchor:content.widthAnchor].active = YES;
    PanelView *panel = [self panelWithContent:content];
    [self appendToolsView:panel];
}

- (void)addNeteasePanel {
    NSView *icon = [self iconTileNamed:@"tray.and.arrow.down" color:[NSColor systemTealColor]];
    NSTextField *title = [self panelTitleLabel:@"转换前歌曲文件"];
    self.neteaseSummaryLabel = [self panelSubtitleLabel:@"正在统计…"];
    NSStackView *titles = [self panelTitlesStackWithViews:@[title, self.neteaseSummaryLabel] spacing:2];
    self.deleteSourceButton = [self actionButtonWithTitle:@"删除源文件"
                                                   symbol:@"trash"
                                                   target:self
                                                   action:@selector(deleteNeteaseSources:)];
    self.deleteSourceButton.contentTintColor = [NSColor systemRedColor];
    self.deleteSourceButton.enabled = NO;
    NSStackView *header = [self horizontalStackWithViews:@[
        icon,
        titles,
        FlexibleSpacer(),
        self.deleteSourceButton,
    ] spacing:8];

    NSTextField *directoryCaption = [self labelWithText:@"目录大小"
                                                   size:10.5
                                                 weight:NSFontWeightMedium
                                                  color:AppTextSecondary()];
    self.neteaseDirectorySizeLabel = [self labelWithText:@"—"
                                                    size:17
                                                  weight:NSFontWeightSemibold
                                                   color:AppAccentCyan()];
    NSStackView *directoryMetric = [self verticalStackWithViews:@[
        directoryCaption,
        self.neteaseDirectorySizeLabel,
    ] spacing:2];

    NSTextField *deletableCaption = [self labelWithText:@"可删除大小"
                                                   size:10.5
                                                 weight:NSFontWeightMedium
                                                  color:AppTextSecondary()];
    deletableCaption.alignment = NSTextAlignmentRight;
    self.neteaseDeletableSizeLabel = [self labelWithText:@"—"
                                                   size:17
                                                 weight:NSFontWeightSemibold
                                                  color:AppAccentGreen()];
    self.neteaseDeletableSizeLabel.alignment = NSTextAlignmentRight;
    NSStackView *deletableMetric = [self verticalStackWithViews:@[
        deletableCaption,
        self.neteaseDeletableSizeLabel,
    ] spacing:2];
    deletableMetric.alignment = NSLayoutAttributeTrailing;
    NSStackView *metrics = [self horizontalStackWithViews:@[
        directoryMetric,
        FlexibleSpacer(),
        deletableMetric,
    ] spacing:16];

    NSStackView *content = [self verticalStackWithViews:@[
        header,
        metrics,
    ] spacing:10];
    [header.widthAnchor constraintEqualToAnchor:content.widthAnchor].active = YES;
    [metrics.widthAnchor constraintEqualToAnchor:content.widthAnchor].active = YES;
    PanelView *panel = [self panelWithContent:content];
    [self appendToolsView:panel];
}

- (void)addUSBPanel {
    NSView *icon = [self iconTileNamed:@"externaldrive" color:[NSColor systemOrangeColor]];
    NSTextField *title = [self panelTitleLabel:@"Serato U 盘"];
    self.usbSummaryLabel = [self panelSubtitleLabel:@"未检测到 U 盘"];
    NSStackView *titles = [self panelTitlesStackWithViews:@[title, self.usbSummaryLabel] spacing:2];
    self.usbButton = [self actionButtonWithTitle:@"转换到 U 盘"
                                          symbol:@"externaldrive.badge.plus"
                                          target:self
                                          action:@selector(exportToUSB:)];
    NSStackView *header = [self horizontalStackWithViews:@[
        icon,
        titles,
        FlexibleSpacer(),
        self.usbButton,
    ] spacing:8];

    self.usbPathLabel = [self pathLabelWithText:@""];
    self.usbPathLabel.hidden = YES;
    self.usbProgressBar = [[NSProgressIndicator alloc] initWithFrame:NSZeroRect];
    self.usbProgressBar.translatesAutoresizingMaskIntoConstraints = NO;
    self.usbProgressBar.style = NSProgressIndicatorStyleBar;
    self.usbProgressBar.indeterminate = NO;
    self.usbProgressBar.minValue = 0;
    self.usbProgressBar.maxValue = 100;
    self.usbProgressBar.doubleValue = 0;
    self.usbProgressBar.hidden = YES;
    self.usbProgressBar.controlSize = NSControlSizeSmall;
    self.usbProgressLabel = [self labelWithText:@""
                                           size:10.5
                                         weight:NSFontWeightRegular
                                          color:AppTextSecondary()];
    self.usbProgressLabel.hidden = YES;

    NSStackView *content = [self verticalStackWithViews:@[
        header,
        self.usbPathLabel,
        self.usbProgressBar,
        self.usbProgressLabel,
    ] spacing:8];
    [header.widthAnchor constraintEqualToAnchor:content.widthAnchor].active = YES;
    [self.usbPathLabel.widthAnchor constraintEqualToAnchor:content.widthAnchor].active = YES;
    [self.usbProgressBar.widthAnchor constraintEqualToAnchor:content.widthAnchor].active = YES;
    PanelView *panel = [self panelWithContent:content];
    [self appendToolsView:panel];
}

- (void)addTaskCenterPanel {
    NSView *icon = [self iconTileNamed:@"gearshape.2"
                                 color:[NSColor systemIndigoColor]];
    NSTextField *title = [self panelTitleLabel:@"任务中心"];
    self.taskSummaryLabel = [self labelWithText:@"后台任务空闲"
                                           size:11.5
                                         weight:NSFontWeightMedium
                                          color:AppTextSecondary()];
    self.taskDetailLabel = [self labelWithText:@""
                                          size:10.5
                                        weight:NSFontWeightRegular
                                         color:AppTextMuted()];
    self.taskDetailLabel.maximumNumberOfLines = 1;
    self.taskDetailLabel.lineBreakMode = NSLineBreakByTruncatingTail;
    for (NSTextField *label in @[title, self.taskSummaryLabel, self.taskDetailLabel]) {
        label.maximumNumberOfLines = 1;
        label.lineBreakMode = NSLineBreakByTruncatingTail;
        [label setContentCompressionResistancePriority:NSLayoutPriorityDefaultLow
                                      forOrientation:NSLayoutConstraintOrientationHorizontal];
        [label setContentHuggingPriority:NSLayoutPriorityDefaultLow
                          forOrientation:NSLayoutConstraintOrientationHorizontal];
    }
    NSStackView *titles = [self verticalStackWithViews:@[
        title,
        self.taskSummaryLabel,
        self.taskDetailLabel,
    ] spacing:2];
    [titles setContentCompressionResistancePriority:NSLayoutPriorityDefaultLow
                                    forOrientation:NSLayoutConstraintOrientationHorizontal];
    self.energyPauseButton = [self iconButtonWithSymbol:@"pause.circle"
                                                 target:self
                                                 action:@selector(toggleEnergyPause:)
                                                tooltip:@"暂停 Essentia 分析"];
    self.energyPauseButton.enabled = NO;
    NSButton *refreshTasks = [self iconButtonWithSymbol:@"arrow.clockwise"
                                                 target:self
                                                 action:@selector(refreshTaskCenterNow:)
                                                tooltip:@"刷新任务状态"];
    NSStackView *header = [self horizontalStackWithViews:@[
        icon,
        titles,
        FlexibleSpacer(),
        self.energyPauseButton,
        refreshTasks,
    ] spacing:8];
    [header setAlignment:NSLayoutAttributeCenterY];
    PanelView *panel = [self panelWithContent:header];
    [self appendToolsView:panel];
}

- (void)addEnergyCalibrationPanel {
    NSView *icon = [self iconTileNamed:@"slider.horizontal.3"
                                 color:AppAccentCyan()];
    NSTextField *title = [self panelTitleLabel:@"能量自校准"];
    self.calibrationStatusBadge = [self chipWithText:@"校准中" color:AppAccentAmber()];
    [self.calibrationStatusBadge.widthAnchor constraintEqualToConstant:52].active = YES;
    [self.calibrationStatusBadge.heightAnchor constraintEqualToConstant:21].active = YES;
    self.calibrationStatusBadge.toolTip =
        @"启用需要累计 50 个锚点，且 1–5 档每档至少 1 首";
    NSStackView *header = [self horizontalStackWithViews:@[
        icon,
        title,
        FlexibleSpacer(),
        self.calibrationStatusBadge,
    ] spacing:8];
    [header setAlignment:NSLayoutAttributeCenterY];

    self.calibrationTargetLabel = [self labelWithText:@"未选择歌曲"
                                                 size:12.5
                                               weight:NSFontWeightSemibold
                                                color:AppTextSecondary()];
    self.calibrationTargetArtistLabel = [self labelWithText:@""
                                                       size:10.5
                                                     weight:NSFontWeightRegular
                                                      color:AppTextSecondary()];
    for (NSTextField *label in @[
        self.calibrationTargetLabel,
        self.calibrationTargetArtistLabel,
    ]) {
        label.maximumNumberOfLines = 1;
        label.lineBreakMode = NSLineBreakByTruncatingTail;
        [label setContentCompressionResistancePriority:NSLayoutPriorityDefaultLow
                                      forOrientation:NSLayoutConstraintOrientationHorizontal];
        [label setContentHuggingPriority:NSLayoutPriorityDefaultLow
                          forOrientation:NSLayoutConstraintOrientationHorizontal];
    }
    NSStackView *targetText = [self verticalStackWithViews:@[
        self.calibrationTargetLabel,
        self.calibrationTargetArtistLabel,
    ] spacing:1];
    [targetText setContentCompressionResistancePriority:NSLayoutPriorityDefaultLow
                                       forOrientation:NSLayoutConstraintOrientationHorizontal];
    self.calibrationBandBadge = [self chipWithText:@"未标定" color:AppTextMuted()];
    [self.calibrationBandBadge.widthAnchor constraintEqualToConstant:46].active = YES;
    [self.calibrationBandBadge.heightAnchor constraintEqualToConstant:18].active = YES;
    [self.calibrationBandBadge setFillColor:[NSColor colorWithWhite:1.0 alpha:0.05]];
    self.calibrationClearButton = [self iconButtonWithSymbol:@"xmark.circle"
                                                      target:self
                                                      action:@selector(clearCurrentCalibration:)
                                                     tooltip:@"清除当前歌曲的校准"];
    self.calibrationClearButton.contentTintColor = AppTextMuted();
    self.calibrationClearButton.enabled = NO;
    NSStackView *targetRow = [self horizontalStackWithViews:@[
        targetText,
        FlexibleSpacer(),
        self.calibrationBandBadge,
        self.calibrationClearButton,
    ] spacing:4];
    PanelView *targetWell = [[PanelView alloc] initWithFrame:NSZeroRect];
    targetWell.cornerRadius = 9.0;
    targetWell.fillColor = [NSColor colorWithWhite:1.0 alpha:0.045];
    targetWell.strokeColor = [NSColor colorWithWhite:1.0 alpha:0.07];
    [targetWell addSubview:targetRow];
    [NSLayoutConstraint activateConstraints:@[
        [targetRow.leadingAnchor constraintEqualToAnchor:targetWell.leadingAnchor constant:8],
        [targetRow.trailingAnchor constraintEqualToAnchor:targetWell.trailingAnchor constant:-3],
        [targetRow.topAnchor constraintEqualToAnchor:targetWell.topAnchor constant:5],
        [targetRow.bottomAnchor constraintEqualToAnchor:targetWell.bottomAnchor constant:-5],
    ]];

    // 1–5 档卡片同时承担「锚点分布」展示与「为当前歌曲标档」操作。
    NSArray<NSColor *> *bandColors = CalibrationBandColors();
    self.calibrationLevel1Button =
        [[EnergyBandTileButton alloc] initWithBandNumber:1 color:bandColors[0]];
    self.calibrationLevel2Button =
        [[EnergyBandTileButton alloc] initWithBandNumber:2 color:bandColors[1]];
    self.calibrationLevel3Button =
        [[EnergyBandTileButton alloc] initWithBandNumber:3 color:bandColors[2]];
    self.calibrationLevel4Button =
        [[EnergyBandTileButton alloc] initWithBandNumber:4 color:bandColors[3]];
    self.calibrationLevel5Button =
        [[EnergyBandTileButton alloc] initWithBandNumber:5 color:bandColors[4]];
    NSArray<NSButton *> *bandTiles = @[
        self.calibrationLevel1Button,
        self.calibrationLevel2Button,
        self.calibrationLevel3Button,
        self.calibrationLevel4Button,
        self.calibrationLevel5Button,
    ];
    NSArray<NSString *> *bandActions = @[
        @"calibrateCurrentTrackLevel1:",
        @"calibrateCurrentTrackLevel2:",
        @"calibrateCurrentTrackLevel3:",
        @"calibrateCurrentTrackLevel4:",
        @"calibrateCurrentTrackLevel5:",
    ];
    NSArray<NSString *> *bandTooltips = @[
        @"把当前歌曲标为 1 档（最低能量）",
        @"把当前歌曲标为 2 档",
        @"把当前歌曲标为 3 档",
        @"把当前歌曲标为 4 档",
        @"把当前歌曲标为 5 档（最高能量）",
    ];
    for (NSInteger index = 0; index < bandTiles.count; index++) {
        NSButton *tile = bandTiles[index];
        tile.target = self;
        tile.action = NSSelectorFromString(bandActions[index]);
        tile.toolTip = bandTooltips[index];
    }
    NSStackView *tiles = [NSStackView stackViewWithViews:bandTiles];
    tiles.translatesAutoresizingMaskIntoConstraints = NO;
    tiles.orientation = NSUserInterfaceLayoutOrientationHorizontal;
    tiles.alignment = NSLayoutAttributeCenterY;
    tiles.distribution = NSStackViewDistributionFillEqually;
    tiles.spacing = 6;

    NSTextField *lowEnergyLabel = [self labelWithText:@"低能量"
                                                  size:10.5
                                                weight:NSFontWeightMedium
                                                 color:AppTextMuted()];
    NSTextField *highEnergyLabel = [self labelWithText:@"高能量"
                                                   size:10.5
                                                 weight:NSFontWeightMedium
                                                  color:AppTextMuted()];
    EnergyGradientBarView *ramp = [[EnergyGradientBarView alloc] initWithFrame:NSZeroRect];
    ramp.translatesAutoresizingMaskIntoConstraints = NO;
    ramp.showsTrack = NO;
    ramp.progress = 1.0;
    [ramp.heightAnchor constraintEqualToConstant:3].active = YES;
    [ramp setContentHuggingPriority:1 forOrientation:NSLayoutConstraintOrientationHorizontal];
    [ramp setContentCompressionResistancePriority:1
                                   forOrientation:NSLayoutConstraintOrientationHorizontal];
    NSStackView *axis = [self horizontalStackWithViews:@[
        lowEnergyLabel,
        ramp,
        highEnergyLabel,
    ] spacing:8];

    self.calibrationProgressLabel = [self labelWithText:@"锚点 0 / 50 · 还需 50 首"
                                                   size:11
                                                 weight:NSFontWeightSemibold
                                                  color:AppTextSecondary()];
    self.calibrationProgressLabel.font =
        [NSFont monospacedDigitSystemFontOfSize:11 weight:NSFontWeightSemibold];
    self.calibrationProgressLabel.alignment = NSTextAlignmentLeft;
    self.calibrationProgressLabel.toolTip =
        @"启用条件：累计 50 首锚点，且 1–5 档每档至少 1 首";
    self.calibrationProgressView = [[EnergyGradientBarView alloc] initWithFrame:NSZeroRect];
    self.calibrationProgressView.translatesAutoresizingMaskIntoConstraints = NO;
    self.calibrationProgressView.showsTrack = YES;
    self.calibrationProgressView.progress = 0.0;
    [self.calibrationProgressView.heightAnchor constraintEqualToConstant:5].active = YES;

    NSStackView *content = [self verticalStackWithViews:@[
        header,
        targetWell,
        tiles,
        axis,
        self.calibrationProgressLabel,
        self.calibrationProgressView,
    ] spacing:8];
    [content setCustomSpacing:4 afterView:self.calibrationProgressLabel];
    for (NSView *view in @[
        header,
        targetWell,
        tiles,
        axis,
        self.calibrationProgressLabel,
        self.calibrationProgressView,
    ]) {
        [view.widthAnchor constraintEqualToAnchor:content.widthAnchor].active = YES;
    }
    PanelView *panel = [self panelWithContent:content];
    [self appendToolsView:panel];
}

- (void)addBeatgridQualityPanel {
    NSView *icon = [self iconTileNamed:@"waveform.badge.magnifyingglass"
                                 color:AppAccentGreen()];
    NSTextField *title = [self panelTitleLabel:@"新歌网格质检"];
    self.beatgridQualitySummaryLabel = [self panelSubtitleLabel:@"尚未质检"];
    for (NSTextField *label in @[title, self.beatgridQualitySummaryLabel]) {
        label.maximumNumberOfLines = 1;
        label.lineBreakMode = NSLineBreakByTruncatingTail;
        [label setContentCompressionResistancePriority:NSLayoutPriorityDefaultLow
                                      forOrientation:NSLayoutConstraintOrientationHorizontal];
        [label setContentHuggingPriority:NSLayoutPriorityDefaultLow
                          forOrientation:NSLayoutConstraintOrientationHorizontal];
    }
    NSStackView *titles = [self verticalStackWithViews:@[
        title,
        self.beatgridQualitySummaryLabel,
    ] spacing:2];
    [titles setContentCompressionResistancePriority:NSLayoutPriorityDefaultLow
                                    forOrientation:NSLayoutConstraintOrientationHorizontal];
    self.beatgridQualityButton = [self actionButtonWithTitle:@"查看详情"
                                                      symbol:@"doc.text.magnifyingglass"
                                                      target:self
                                                      action:@selector(showBeatgridQualityDetails:)];
    self.beatgridQualityButton.toolTip = @"查看最近新歌网格质检";
    NSStackView *header = [self horizontalStackWithViews:@[
        icon,
        titles,
        FlexibleSpacer(),
        self.beatgridQualityButton,
    ] spacing:8];
    [header setAlignment:NSLayoutAttributeCenterY];
    PanelView *panel = [self panelWithContent:header];
    [self appendToolsView:panel];
}

- (void)addSessionSummaryPanel {
    NSView *icon = [self iconTileNamed:@"music.mic"
                                 color:AppAccentPink()];
    NSTextField *title = [self panelTitleLabel:@"最近演出"];
    self.sessionSummaryLabel = [self panelSubtitleLabel:@"尚未完成演出"];
    for (NSTextField *label in @[title, self.sessionSummaryLabel]) {
        label.maximumNumberOfLines = 1;
        label.lineBreakMode = NSLineBreakByTruncatingTail;
        [label setContentCompressionResistancePriority:NSLayoutPriorityDefaultLow
                                      forOrientation:NSLayoutConstraintOrientationHorizontal];
        [label setContentHuggingPriority:NSLayoutPriorityDefaultLow
                          forOrientation:NSLayoutConstraintOrientationHorizontal];
    }
    NSStackView *titles = [self verticalStackWithViews:@[
        title,
        self.sessionSummaryLabel,
    ] spacing:2];
    [titles setContentCompressionResistancePriority:NSLayoutPriorityDefaultLow
                                    forOrientation:NSLayoutConstraintOrientationHorizontal];
    self.sessionExportButton = [self iconButtonWithSymbol:@"square.and.arrow.up"
                                                   target:self
                                                   action:@selector(exportSessionProfile:)
                                                  tooltip:@"导出演出档案（换电脑迁移）"];
    self.sessionImportButton = [self iconButtonWithSymbol:@"square.and.arrow.down"
                                                   target:self
                                                   action:@selector(importSessionProfile:)
                                                  tooltip:@"导入演出档案"];
    self.sessionDetailsButton = [self actionButtonWithTitle:@"演出历史"
                                                     symbol:@"clock.arrow.circlepath"
                                                     target:self
                                                     action:@selector(showLastSessionDetails:)];
    self.sessionDetailsButton.toolTip = @"查看全部演出历史";
    self.sessionDetailsButton.enabled = NO;
    NSStackView *header = [self horizontalStackWithViews:@[
        icon,
        titles,
        FlexibleSpacer(),
        self.sessionExportButton,
        self.sessionImportButton,
        self.sessionDetailsButton,
    ] spacing:8];
    [header setAlignment:NSLayoutAttributeCenterY];
    PanelView *panel = [self panelWithContent:header];
    panel.fillColor = RGBAColor(0x1B2130, 0.96);
    panel.strokeColor = [AppAccentPink() colorWithAlphaComponent:0.28];
    [self appendToolsView:panel];
}

- (void)addPreflightPanel {
    NSView *icon = [self iconTileNamed:@"stethoscope"
                                 color:AppAccentGreen()];
    NSTextField *title = [self panelTitleLabel:@"演出前体检"];
    self.preflightSummaryLabel = [self panelSubtitleLabel:@"尚未体检"];
    for (NSTextField *label in @[title, self.preflightSummaryLabel]) {
        label.maximumNumberOfLines = 1;
        label.lineBreakMode = NSLineBreakByTruncatingTail;
        [label setContentCompressionResistancePriority:NSLayoutPriorityDefaultLow
                                      forOrientation:NSLayoutConstraintOrientationHorizontal];
        [label setContentHuggingPriority:NSLayoutPriorityDefaultLow
                          forOrientation:NSLayoutConstraintOrientationHorizontal];
    }
    NSStackView *titles = [self verticalStackWithViews:@[
        title,
        self.preflightSummaryLabel,
    ] spacing:2];
    [titles setContentCompressionResistancePriority:NSLayoutPriorityDefaultLow
                                    forOrientation:NSLayoutConstraintOrientationHorizontal];
    self.preflightButton = [self actionButtonWithTitle:@"开始体检"
                                                symbol:@"checkmark.circle"
                                                target:self
                                                action:@selector(runPreflightCheck:)];
    self.preflightButton.toolTip = @"开始演出前体检";
    NSStackView *header = [self horizontalStackWithViews:@[
        icon,
        titles,
        FlexibleSpacer(),
        self.preflightButton,
    ] spacing:8];
    [header setAlignment:NSLayoutAttributeCenterY];
    PanelView *panel = [self panelWithContent:header];
    [self appendToolsView:panel];
}

- (void)addRecentSection {
    [self appendToolsView:[self sectionTitleLabel:@"最近转换"]];
    self.recentStack = [self verticalStackWithViews:@[] spacing:6];
    NSTextField *empty = [self labelWithText:@"暂无转换记录"
                                        size:11
                                      weight:NSFontWeightRegular
                                       color:[NSColor tertiaryLabelColor]];
    [self.recentStack addArrangedSubview:empty];
    PanelView *panel = [self panelWithContent:self.recentStack];
    [self appendToolsView:panel];
}

#pragma mark - Status UI

- (void)setPhaseTitle:(NSString *)title
                detail:(NSString *)detail
                 color:(NSColor *)color
                  busy:(BOOL)busy {
    self.statusTitleLabel.stringValue = title ?: @"";
    self.statusDetailLabel.stringValue = detail ?: @"";
    self.statusTitleLabel.textColor = color ?: AppTextPrimary();
    self.statusSpinner.hidden = !busy;
    self.statusDot.hidden = busy;
    if (busy) {
        [self.statusSpinner startAnimation:nil];
    } else {
        [self.statusSpinner stopAnimation:nil];
        self.statusDot.layer.backgroundColor =
            (color ?: AppTextMuted()).CGColor;
    }
    self.launcherView.statusColor = busy
        ? AppAccentCyan()
        : (color ?: AppTextMuted());
}

- (void)refreshUI {
    self.autoSwitch.enabled = !self.usbExportInFlight;
    if (!self.autoEnabled) {
        [self setPhaseTitle:@"自动整理已关闭"
                     detail:[NSString stringWithFormat:@"已转换 %@ 首歌曲",
                             IntegerText([self convertedTrackCount])]
                      color:AppTextMuted()
                       busy:NO];
    } else {
        [self updateIdleStatus];
    }
}

- (NSInteger)pendingCount {
    NSData *data = [NSData dataWithContentsOfFile:ProjectPath(@"state/pending_serato.json")];
    if (!data) {
        return 0;
    }
    id value = [NSJSONSerialization JSONObjectWithData:data options:0 error:nil];
    return [value isKindOfClass:[NSArray class]] ? (NSInteger)[value count] : 0;
}

- (void)updateIdleStatus {
    [self updateAutoSwitchAppearance];
    if (!AppConfigurationIsComplete()) {
        [self setPhaseTitle:@"首次配置"
                     detail:@"点击右上角设置，确认歌曲目录和 Crate；Serato 会自动检测"
                      color:AppAccentAmber()
                       busy:NO];
        return;
    }
    if (![self automationPermissionsReady]) {
        [self setPhaseTitle:@"需要一次性权限"
                     detail:@"请按引导完成辅助功能和屏幕录制授权"
                      color:[NSColor systemOrangeColor]
                       busy:YES];
        return;
    }
    if (!self.autoEnabled) {
        [self setPhaseTitle:@"自动整理已关闭"
                     detail:[NSString stringWithFormat:@"已转换 %@ 首歌曲",
                             IntegerText([self convertedTrackCount])]
                      color:[NSColor systemGrayColor]
                       busy:NO];
        return;
    }

    NSDictionary *status = [self readJSON:ProjectPath(@"state/background_status.json")];
    if (status.count == 0) {
        [self setPhaseTitle:@"后台监听启动中"
                     detail:@"正在准备自动转换流程"
                      color:AppAccentCyan()
                       busy:YES];
        return;
    }

    NSString *phase = [status[@"phase"] isKindOfClass:[NSString class]]
        ? status[@"phase"] : @"idle";
    NSString *title = [status[@"title"] isKindOfClass:[NSString class]]
        ? status[@"title"] : @"";
    NSString *detail = [status[@"detail"] isKindOfClass:[NSString class]]
        ? status[@"detail"] : @"";
    BOOL busy = [status[@"busy"] boolValue];
    NSColor *color = AppAccentGreen();
    if ([phase isEqualToString:@"analyzing"] || [phase isEqualToString:@"finishing"]
        || [phase isEqualToString:@"importing"] || [phase isEqualToString:@"starting_serato"]
        || [phase isEqualToString:@"collecting"]) {
        color = AppAccentCyan();
    } else if ([phase isEqualToString:@"needs_permissions"]
               || [phase isEqualToString:@"error"]
               || [phase isEqualToString:@"waiting"]) {
        color = AppAccentAmber();
    } else if ([phase isEqualToString:@"idle"]
               || [phase isEqualToString:@"imported_open"]
               || [phase isEqualToString:@"complete"]) {
        color = AppAccentGreen();
    }
    [self setPhaseTitle:(title.length > 0 ? title : @"后台监听运行中")
                 detail:(detail.length > 0
                         ? detail
                         : [NSString stringWithFormat:@"已转换 %@ 首歌曲",
                            IntegerText([self convertedTrackCount])])
                  color:color
                   busy:busy];
}

- (void)updateAutoSwitchAppearance {
    if (!self.autoSwitchPanel || !self.autoSwitchLabel) {
        return;
    }
    BOOL active = self.autoEnabled
        && self.autoSwitch.state == NSControlStateValueOn;
    self.autoSwitchPanel.fillColor = [NSColor colorWithWhite:1.0 alpha:0.04];
    self.autoSwitchPanel.strokeColor = [NSColor colorWithWhite:1.0 alpha:0.10];
    [self.autoSwitchPanel setNeedsDisplay:YES];
    self.autoSwitchLabel.textColor = active ? AppAccentGreen() : AppTextSecondary();
    [self.autoSwitch setNeedsDisplay:YES];
}

- (NSInteger)convertedTrackCount {
    if (self.storageReport[@"converted_count"] != nil) {
        return [self.storageReport[@"converted_count"] integerValue];
    }
    NSTimeInterval now = Uptime();
    if (now - self.lastConvertedCountRefresh < 2.0) {
        return self.cachedConvertedTrackCount;
    }
    self.lastConvertedCountRefresh = now;
    NSDictionary *manifest = [self readJSON:ProjectPath(@"state/processed.json")];
    self.cachedConvertedTrackCount = (NSInteger)manifest.count;
    return self.cachedConvertedTrackCount;
}

#pragma mark - Python / watcher

- (NSArray<NSString *> *)pythonCandidates {
    NSMutableArray<NSString *> *paths = [NSMutableArray array];
    [paths addObject:ProjectPath(@"python/bin/python3")];
    [paths addObject:[[[NSBundle mainBundle] resourcePath]
        stringByAppendingPathComponent:@"python/bin/python3"]];
    [paths addObjectsFromArray:@[
        @"/opt/homebrew/bin/python3",
        @"/usr/local/bin/python3",
        @"/Library/Frameworks/Python.framework/Versions/Current/bin/python3",
        @"/Library/Developer/CommandLineTools/usr/bin/python3",
        [NSHomeDirectory() stringByAppendingPathComponent:@".pyenv/shims/python3"],
        @"/usr/bin/python3",
    ]];
    NSMutableArray<NSString *> *unique = [NSMutableArray array];
    NSMutableSet<NSString *> *seen = [NSMutableSet set];
    for (NSString *path in paths) {
        if (![seen containsObject:path]) {
            [seen addObject:path];
            [unique addObject:path];
        }
    }
    return unique;
}

- (BOOL)validatePythonAtPath:(NSString *)path output:(NSString **)output {
    if (![[NSFileManager defaultManager] isExecutableFileAtPath:path]) {
        if (output) *output = @"文件不存在或不可执行";
        return NO;
    }
    NSTask *probe = [[NSTask alloc] init];
    probe.executableURL = [NSURL fileURLWithPath:path];
    probe.arguments = @[@"-c", @"import sys; print(sys.version.split()[0])"];
    NSPipe *pipe = [NSPipe pipe];
    probe.standardOutput = pipe;
    probe.standardError = pipe;
    @try {
        NSError *launchError = nil;
        if (![probe launchAndReturnError:&launchError]) {
            if (output) *output = launchError.localizedDescription ?: @"无法启动";
            return NO;
        }
        [probe waitUntilExit];
    } @catch (NSException *exception) {
        if (output) *output = exception.reason ?: @"无法启动";
        return NO;
    }
    NSData *data = [[pipe fileHandleForReading] readDataToEndOfFile];
    if (output) {
        *output = [[[NSString alloc] initWithData:data encoding:NSUTF8StringEncoding]
            stringByTrimmingCharactersInSet:[NSCharacterSet whitespaceAndNewlineCharacterSet]] ?: @"";
    }
    return probe.terminationStatus == 0;
}

- (NSString *)pythonPathOrFailure:(NSString **)failure {
    if (self.resolvedPythonPath) {
        if ([self validatePythonAtPath:self.resolvedPythonPath output:nil]) {
            return self.resolvedPythonPath;
        }
        self.resolvedPythonPath = nil;
    }
    NSMutableArray<NSString *> *details = [NSMutableArray array];
    for (NSString *path in [self pythonCandidates]) {
        NSString *probe = nil;
        if ([self validatePythonAtPath:path output:&probe]) {
            self.resolvedPythonPath = path;
            return path;
        }
        [details addObject:[NSString stringWithFormat:@"%@：%@", path, probe ?: @"不可用"]];
    }
    if (failure) {
        *failure = [NSString stringWithFormat:
            @"没有找到可用的 Python 3。\n\n%@", [details componentsJoinedByString:@"\n"]];
    }
    return nil;
}

- (NSMutableDictionary<NSString *, NSString *> *)pythonEnvironment {
    NSMutableDictionary<NSString *, NSString *> *environment =
        [[[NSProcessInfo processInfo] environment] mutableCopy];
    environment[@"PYTHONUNBUFFERED"] = @"1";
    environment[@"PYTHONNOUSERSITE"] = @"1";
    environment[@"PYTHONPATH"] = AppResourceRoot();
    environment[@"CRATEFLOW_APP_ROOT"] = AppResourceRoot();
    environment[@"CRATEFLOW_DATA_DIR"] = UserDataRoot();
    environment[@"CRATEFLOW_CONFIG_FILE"] = AppConfigFilePath();
    environment[@"CRATEFLOW_SERATO_APP_PATH"] = ConfiguredSeratoAppPath();
    environment[@"CRATEFLOW_SERATO_DATA_DIR"] = V2SeratoDataDirectory();
    environment[@"CRATEFLOW_SERATO_CRATE_NAME"] = ConfiguredCrateName();
    environment[@"CRATEFLOW_RELEASE_BUILD"] = CRATEFLOW_RELEASE_BUILD ? @"1" : @"0";
    environment[@"PATH"] = @"/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin";
    NSString *numbaCache = ProjectPath(@"state/numba-cache");
    [[NSFileManager defaultManager] createDirectoryAtPath:numbaCache
                              withIntermediateDirectories:YES
                                               attributes:nil
                                                    error:nil];
    environment[@"NUMBA_CACHE_DIR"] = numbaCache;
    return environment;
}

- (NSFileHandle *)logHandleNamed:(NSString *)name {
    NSString *logDir = ProjectPath(@"logs");
    NSString *logPath = [logDir stringByAppendingPathComponent:name];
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

- (NSFileHandle *)watcherLogHandle {
    return [self logHandleNamed:@"watcher-launch.log"];
}

- (NSInteger)runScript:(NSString *)script
             arguments:(NSArray<NSString *> *)arguments
            executable:(NSString *)pythonPath
                output:(NSString **)output
                 error:(NSString **)error {
    if (pythonPath.length == 0) {
        if (error) *error = @"Python 路径不可用";
        return -1;
    }

    NSTask *task = [[NSTask alloc] init];
    task.executableURL = [NSURL fileURLWithPath:pythonPath];
    task.arguments = [@[@"-B", script] arrayByAddingObjectsFromArray:arguments ?: @[]];
    task.currentDirectoryURL = [NSURL fileURLWithPath:ProjectPath(@"")];
    task.environment = [self pythonEnvironment];
    NSPipe *pipe = [NSPipe pipe];
    task.standardOutput = pipe;
    task.standardError = pipe;
    NSData *data = nil;
    @try {
        NSError *launchError = nil;
        if (![task launchAndReturnError:&launchError]) {
            if (error) *error = launchError.localizedDescription ?: @"Python 进程启动失败";
            return -1;
        }
        data = [[pipe fileHandleForReading] readDataToEndOfFile];
        [task waitUntilExit];
    } @catch (NSException *exception) {
        if (error) *error = exception.reason ?: @"Python 进程启动失败";
        return -1;
    }
    NSString *text = [[NSString alloc] initWithData:data encoding:NSUTF8StringEncoding] ?: @"";
    if (output) *output = text;
    if (task.terminationStatus != 0 && error) {
        *error = text;
    }
    return task.terminationStatus;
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
    return [self runScript:script
                 arguments:arguments
                executable:pythonPath
                    output:output
                     error:error];
}

- (NSString *)analysisPythonPath {
    NSArray<NSString *> *candidates = @[
        ProjectPath(@"python/bin/python3"),
        ProjectPath(@".venv-analysis/bin/python3"),
    ];
    for (NSString *path in candidates) {
        if ([[NSFileManager defaultManager] isExecutableFileAtPath:path]) {
            return path;
        }
    }
    return nil;
}

- (NSDictionary *)dictionaryFromOutput:(NSString *)text {
    if (!text.length) {
        return nil;
    }
    NSData *data = [text dataUsingEncoding:NSUTF8StringEncoding];
    id value = data ? [NSJSONSerialization JSONObjectWithData:data options:0 error:nil] : nil;
    if ([value isKindOfClass:[NSDictionary class]]) {
        return value;
    }
    NSRange first = [text rangeOfString:@"{"];
    NSRange last = [text rangeOfString:@"}" options:NSBackwardsSearch];
    if (first.location != NSNotFound && last.location != NSNotFound && last.location > first.location) {
        NSString *candidate = [text substringWithRange:NSMakeRange(first.location, last.location - first.location + 1)];
        NSData *candidateData = [candidate dataUsingEncoding:NSUTF8StringEncoding];
        id parsed = candidateData ? [NSJSONSerialization JSONObjectWithData:candidateData options:0 error:nil] : nil;
        if ([parsed isKindOfClass:[NSDictionary class]]) {
            return parsed;
        }
    }
    return nil;
}

- (BOOL)isWatcherRunning {
    if (self.watcherTask && self.watcherTask.isRunning) {
        return YES;
    }
    NSDictionary *runtime = [self readJSON:ProjectPath(@"state/runtime.json")];
    NSNumber *pidNumber = runtime[@"pid"];
    if (!pidNumber) {
        return NO;
    }
    pid_t pid = pidNumber.intValue;
    if (pid > 0 && kill(pid, 0) == 0) {
        return YES;
    }
    [self writeJSON:ProjectPath(@"state/runtime.json") value:@{@"running": @NO}];
    return NO;
}

- (BOOL)startWatcher {
    if ([self isWatcherRunning]) {
        return YES;
    }
    NSString *failure = nil;
    NSString *pythonPath = [self pythonPathOrFailure:&failure];
    if (!pythonPath) {
        [self showAlert:@"无法开启自动整理" informative:failure];
        return NO;
    }
    NSTask *task = [[NSTask alloc] init];
    task.executableURL = [NSURL fileURLWithPath:pythonPath];
    task.arguments = @[
        @"-B",
        ProjectPath(@"watcher.py"),
        @"--parent-pid",
        [NSString stringWithFormat:@"%d", getpid()],
    ];
    task.currentDirectoryURL = [NSURL fileURLWithPath:ProjectPath(@"")];
    task.environment = [self pythonEnvironment];
    task.standardOutput = [self watcherLogHandle];
    task.standardError = task.standardOutput;
    NSError *launchError = nil;
    if (![task launchAndReturnError:&launchError]) {
        [self showAlert:@"无法开启自动整理" informative:launchError.localizedDescription ?: @"监听进程启动失败"];
        return NO;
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
            [strongSelf writeJSON:ProjectPath(@"state/runtime.json") value:@{
                @"running": @NO,
                @"exit_status": @(finishedTask.terminationStatus),
            }];
        });
    };
    [self writeJSON:ProjectPath(@"state/runtime.json") value:@{
        @"running": @YES,
        @"pid": @(task.processIdentifier),
        @"started_at": @(time(NULL)),
    }];
    return YES;
}

- (void)stopWatcher {
    NSDictionary *runtime = [self readJSON:ProjectPath(@"state/runtime.json")];
    pid_t pid = [runtime[@"pid"] intValue];
    if (self.watcherTask && self.watcherTask.isRunning) {
        [self.watcherTask terminate];
        self.watcherTask = nil;
    } else if (pid > 0 && kill(pid, 0) == 0) {
        kill(pid, SIGTERM);
    }
    [self writeJSON:ProjectPath(@"state/runtime.json") value:@{@"running": @NO}];
}

- (BOOL)startRecommender {
    if (self.recommenderTask && self.recommenderTask.isRunning) {
        return YES;
    }
    NSString *failure = nil;
    NSString *pythonPath = [self analysisPythonPath];
    if (!pythonPath) {
        pythonPath = [self pythonPathOrFailure:&failure];
    }
    if (!pythonPath) {
        self.recommenderRetryAfter = Uptime() + 10.0;
        return NO;
    }
    NSTask *task = [[NSTask alloc] init];
    task.executableURL = [NSURL fileURLWithPath:pythonPath];
    task.arguments = @[
        @"-B",
        ProjectPath(@"recommendations.py"),
        @"--watch",
        @"--parent-pid",
        [NSString stringWithFormat:@"%d", getpid()],
    ];
    task.currentDirectoryURL = [NSURL fileURLWithPath:ProjectPath(@"")];
    task.environment = [self pythonEnvironment];
    task.standardOutput = [self logHandleNamed:@"recommender-launch.log"];
    task.standardError = task.standardOutput;
    NSError *launchError = nil;
    if (![task launchAndReturnError:&launchError]) {
        self.recommenderRetryAfter = Uptime() + 10.0;
        return NO;
    }
    self.recommenderTask = task;
    __weak AppDelegate *weakSelf = self;
    task.terminationHandler = ^(NSTask *finishedTask) {
        dispatch_async(dispatch_get_main_queue(), ^{
            AppDelegate *strongSelf = weakSelf;
            if (!strongSelf) return;
            if (strongSelf.recommenderTask == finishedTask) {
                strongSelf.recommenderTask = nil;
            }
            strongSelf.recommenderRetryAfter = Uptime() + 3.0;
        });
    };
    return YES;
}

- (void)stopRecommender {
    if (self.recommenderTask && self.recommenderTask.isRunning) {
        [self.recommenderTask terminate];
    }
    self.recommenderTask = nil;
}

- (BOOL)startDiscoveryWatcher {
    if (!ConfiguredDiscoveryEnabled()) {
        return NO;
    }
    if (self.discoveryTask && self.discoveryTask.isRunning) {
        return YES;
    }
    NSString *failure = nil;
    NSString *pythonPath = [self pythonPathOrFailure:&failure];
    if (!pythonPath) {
        self.discoveryRetryAfter = Uptime() + 10.0;
        return NO;
    }
    NSTask *task = [[NSTask alloc] init];
    task.executableURL = [NSURL fileURLWithPath:pythonPath];
    task.arguments = @[
        @"-B",
        ProjectPath(@"netease_discovery.py"),
        @"watch",
        @"--parent-pid",
        [NSString stringWithFormat:@"%d", getpid()],
    ];
    task.currentDirectoryURL = [NSURL fileURLWithPath:ProjectPath(@"")];
    task.environment = [self pythonEnvironment];
    task.standardOutput = [self logHandleNamed:@"discovery-launch.log"];
    task.standardError = task.standardOutput;
    NSError *launchError = nil;
    if (![task launchAndReturnError:&launchError]) {
        self.discoveryRetryAfter = Uptime() + 10.0;
        return NO;
    }
    self.discoveryTask = task;
    __weak AppDelegate *weakSelf = self;
    task.terminationHandler = ^(NSTask *finishedTask) {
        dispatch_async(dispatch_get_main_queue(), ^{
            AppDelegate *strongSelf = weakSelf;
            if (!strongSelf) return;
            if (strongSelf.discoveryTask == finishedTask) {
                strongSelf.discoveryTask = nil;
            }
            strongSelf.discoveryRetryAfter = Uptime() + 3.0;
        });
    };
    return YES;
}

- (void)stopDiscoveryWatcher {
    if (self.discoveryTask && self.discoveryTask.isRunning) {
        [self.discoveryTask terminate];
    }
    self.discoveryTask = nil;
}

#pragma mark - Polling

- (void)tick {
    if (!self.resolvedPythonPath) {
        [self pythonPathOrFailure:nil];
    }
    NSTimeInterval tickNow = Uptime();
    if (tickNow - self.lastIdleStatusRefresh >= 0.5) {
        self.lastIdleStatusRefresh = tickNow;
        [self updateIdleStatus];
    }
    [self refreshRecommendations];
    [self refreshVisibleToolsPanels];
    if (self.screenBPMTrackingEnabled) {
        [self sampleLiveDeckBPMsIfNeeded];
    }
    if (ConfiguredDiscoveryEnabled()) {
        [self refreshDiscovery];
    }

    NSTimeInterval now = Uptime();
    if (self.configuredServicesStarted
        && (!self.recommenderTask || !self.recommenderTask.isRunning)
        && now >= self.recommenderRetryAfter) {
        [self startRecommender];
    }
    if (self.configuredServicesStarted
        && ConfiguredDiscoveryEnabled()
        && (!self.discoveryTask || !self.discoveryTask.isRunning)
        && now >= self.discoveryRetryAfter) {
        [self startDiscoveryWatcher];
    }
}

- (void)refreshStorageReport {
    if (self.storageInFlight) {
        return;
    }
    self.storageInFlight = YES;
    self.lastStorageRefresh = Uptime();
    __weak AppDelegate *weakSelf = self;
    dispatch_async(self.workerQueue, ^{
        AppDelegate *strongSelf = weakSelf;
        if (!strongSelf) return;
        NSString *output = nil;
        NSString *error = nil;
        NSInteger code = [strongSelf runPythonScript:ProjectPath(@"storage_report.py")
                                           arguments:@[@"--json"]
                                              output:&output
                                               error:&error];
        NSDictionary *payload = code == 0 ? [strongSelf dictionaryFromOutput:output] : nil;
        dispatch_async(dispatch_get_main_queue(), ^{
            AppDelegate *mainSelf = weakSelf;
            if (!mainSelf) return;
            mainSelf.storageInFlight = NO;
            if (payload) {
                mainSelf.storageReport = [payload mutableCopy];
                [mainSelf applyStorageReport:payload];
                if (mainSelf.autoEnabled && !mainSelf.uiBatchRunning) {
                    [mainSelf updateIdleStatus];
                }
            }
        });
    });
}

#pragma mark - Recommendations

- (void)refreshRecommendations {
    NSString *path = ProjectPath(@"state/recommendations.json");
    NSDictionary *attributes = [[NSFileManager defaultManager]
        attributesOfItemAtPath:path
                         error:nil];
    NSTimeInterval mtime = [attributes[NSFileModificationDate] timeIntervalSince1970];
    if (mtime > 0
        && mtime <= self.lastRecommendationFileMTime
        && self.lastRecommendationTimestamp > 0) {
        return;
    }
    NSDictionary *payload = [self readJSON:path];
    if (payload.count == 0) {
        // An atomic replace can race with the stat above. Leave the previous
        // mtime untouched so the next tick retries instead of caching a
        // transient read failure forever.
        if (self.recommendationPayload.count == 0) {
            [self renderNowPlayingEmpty];
        }
        return;
    }
    NSTimeInterval updated = SafeDouble(payload[@"updated_at"]);
    if (updated <= 0) {
        return;
    }
    self.lastRecommendationFileMTime = mtime;
    if (updated > self.lastRecommendationTimestamp) {
        self.lastRecommendationTimestamp = updated;
        self.recommendationPayload = payload;
        [self applyRecommendationPayload];
    }
}

- (NSUInteger)activeLiveDeckMask {
    NSArray *decks = [self.recommendationPayload[@"decks"] isKindOfClass:[NSArray class]]
        ? self.recommendationPayload[@"decks"] : @[];
    NSUInteger mask = 0;
    for (NSDictionary *deck in decks) {
        if ([deck isKindOfClass:[NSDictionary class]]
            && SafeBool(deck[@"is_active"])) {
            NSInteger number = SafeInteger(deck[@"deck"]);
            if (number == 1 || number == 3) {
                mask |= 1;
            } else if (number == 2 || number == 4) {
                mask |= 2;
            }
        }
    }
    return mask;
}

- (void)publishLiveDeckBPMStateWithRefresh:(BOOL)refresh {
    NSTimeInterval now = [[NSDate date] timeIntervalSince1970];
    NSMutableDictionary *payload = [NSMutableDictionary dictionaryWithDictionary:@{
        @"updated_at": @(now),
    }];
    for (NSString *side in @[@"left", @"right"]) {
        NSDictionary *sample = self.stableLiveDeckBPM[side];
        if (![sample isKindOfClass:[NSDictionary class]]) {
            continue;
        }
        payload[side] = sample;
    }
    [self writeJSON:ProjectPath(@"state/live_deck_bpm.json")
              value:payload];
    if (refresh) {
        [self writeJSON:ProjectPath(@"state/recommendation_refresh.json")
                  value:@{@"requested_at": @(now)}];
    }
}

- (void)clearLiveDeckBPMStateIfNeeded {
    if (self.stableLiveDeckBPM.count == 0
        && self.pendingLiveDeckBPM.count == 0
        && self.missingLiveDeckBPM.count == 0) {
        return;
    }
    [self.stableLiveDeckBPM removeAllObjects];
    [self.pendingLiveDeckBPM removeAllObjects];
    [self.missingLiveDeckBPM removeAllObjects];
    [self publishLiveDeckBPMStateWithRefresh:YES];
}

- (void)sampleLiveDeckBPMsIfNeeded {
    NSTimeInterval now = Uptime();
    NSUInteger deckMask = [self activeLiveDeckMask];
    BOOL shouldSample =
        [SeratoUIAutomation isSeratoRunning]
        && [SeratoUIAutomation hasScreenCapturePermission]
        && deckMask != 0;
    if (!shouldSample) {
        self.previousLiveDeckMask = 0;
        self.liveBPMSampleGeneration++;
        self.liveBPMSampleInFlight = NO;
        [self clearLiveDeckBPMStateIfNeeded];
        return;
    }
    if (deckMask != self.previousLiveDeckMask) {
        self.previousLiveDeckMask = deckMask;
        self.lastLiveBPMChangeAt = now;
        self.liveBPMSampleGeneration++;
        self.liveBPMSampleInFlight = NO;
    }
    if (self.liveBPMWorkerRunning) {
        if (self.liveBPMSampleInFlight
            && now - self.liveBPMSampleStartedAt >= 4.0) {
            // A first-use permission prompt can block the capture call. Do not
            // queue retries behind it; the next tick resumes after it returns.
            self.liveBPMSampleGeneration++;
            self.liveBPMSampleInFlight = NO;
            self.lastLiveBPMSample = now;
        }
        return;
    }
    BOOL rapidSample = self.pendingLiveDeckBPM.count > 0
        || now - self.lastLiveBPMChangeAt < 0.45;
    NSTimeInterval sampleInterval = rapidSample ? 0.15 : 0.55;
    if (now - self.lastLiveBPMSample < sampleInterval) {
        return;
    }
    self.lastLiveBPMSample = now;
    self.liveBPMSampleStartedAt = now;
    self.liveBPMWorkerRunning = YES;
    self.liveBPMSampleInFlight = YES;
    NSUInteger generation = ++self.liveBPMSampleGeneration;
    __weak AppDelegate *weakSelf = self;
    dispatch_async(self.liveBPMQueue, ^{
        AppDelegate *strongSelf = weakSelf;
        if (!strongSelf) {
            return;
        }
        NSString *sampleError = nil;
        NSDictionary *sample =
            [SeratoUIAutomation sampleLiveDeckStateForDeckMask:deckMask
                                                         error:&sampleError];
        dispatch_async(dispatch_get_main_queue(), ^{
            AppDelegate *mainSelf = weakSelf;
            if (!mainSelf) {
                return;
            }
            mainSelf.liveBPMWorkerRunning = NO;
            if (mainSelf.liveBPMSampleGeneration != generation) {
                mainSelf.liveBPMSampleInFlight = NO;
                return;
            }
            mainSelf.liveBPMSampleInFlight = NO;
            [mainSelf applyLiveDeckBPMSample:sample ?: @{}];
        });
    });
}

- (void)applyLiveDeckBPMSample:(NSDictionary *)sample {
    NSTimeInterval now = Uptime();
    BOOL changed = NO;
    NSArray<NSString *> *sides = @[@"left", @"right"];
    for (NSString *side in sides) {
        NSString *bpmKey = [side stringByAppendingString:@"_bpm"];
        NSString *pitchKey = [side stringByAppendingString:@"_pitch_percent"];
        NSNumber *bpmNumber = [sample[bpmKey] isKindOfClass:[NSNumber class]]
            ? sample[bpmKey] : nil;
        if (!bpmNumber || bpmNumber.doubleValue <= 0.0) {
            if (self.stableLiveDeckBPM[side] || self.pendingLiveDeckBPM[side]) {
                NSNumber *missingSince = self.missingLiveDeckBPM[side];
                if (!missingSince) {
                    self.missingLiveDeckBPM[side] = @(now);
                } else if (now - missingSince.doubleValue >= 0.9) {
                    [self.stableLiveDeckBPM removeObjectForKey:side];
                    [self.pendingLiveDeckBPM removeObjectForKey:side];
                    [self.missingLiveDeckBPM removeObjectForKey:side];
                    changed = YES;
                }
            }
            continue;
        }
        [self.missingLiveDeckBPM removeObjectForKey:side];
        NSDictionary *stable = self.stableLiveDeckBPM[side];
        NSNumber *pitchNumber =
            [sample[pitchKey] isKindOfClass:[NSNumber class]]
                ? sample[pitchKey] : nil;
        BOOL pitchAvailable = pitchNumber != nil
            || [stable[@"pitch_available"] boolValue];
        double pitch = pitchNumber
            ? pitchNumber.doubleValue
            : ([stable[@"pitch_percent"] isKindOfClass:[NSNumber class]]
                ? [stable[@"pitch_percent"] doubleValue] : 0.0);
        NSDictionary *current = @{
            @"bpm": bpmNumber,
            @"pitch_percent": @(pitch),
            @"pitch_available": @(pitchAvailable),
        };
        if (!stable) {
            self.stableLiveDeckBPM[side] = current;
            [self.pendingLiveDeckBPM removeObjectForKey:side];
            self.lastLiveBPMChangeAt = now;
            changed = YES;
            continue;
        }
        double stableBpm = [stable[@"bpm"] doubleValue];
        double stablePitch = [stable[@"pitch_percent"] doubleValue];
        if (fabs(bpmNumber.doubleValue - stableBpm) <= 0.15
            && fabs(pitch - stablePitch) <= 0.2) {
            [self.pendingLiveDeckBPM removeObjectForKey:side];
            continue;
        }
        NSDictionary *pending = self.pendingLiveDeckBPM[side];
        if (pending) {
            double pendingBpm = [pending[@"bpm"] doubleValue];
            double pendingPitch = [pending[@"pitch_percent"] doubleValue];
            if (fabs(bpmNumber.doubleValue - pendingBpm) <= 0.15
                && fabs(pitch - pendingPitch) <= 0.2) {
                if (now - [pending[@"since"] doubleValue] >= 0.15) {
                    self.stableLiveDeckBPM[side] = current;
                    [self.pendingLiveDeckBPM removeObjectForKey:side];
                    self.lastLiveBPMChangeAt = now;
                    changed = YES;
                }
                continue;
            }
        }
        NSMutableDictionary *nextPending = [current mutableCopy];
        nextPending[@"since"] = @(now);
        self.pendingLiveDeckBPM[side] = nextPending;
        self.lastLiveBPMChangeAt = now;
    }
    if (changed) {
        [self publishLiveDeckBPMStateWithRefresh:YES];
    }
}

- (void)refreshDiscovery {
    if (!ConfiguredDiscoveryEnabled()) {
        return;
    }
    NSString *path = ProjectPath(@"state/netease_suggestions.json");
    NSDictionary *attributes = [[NSFileManager defaultManager]
        attributesOfItemAtPath:path
                         error:nil];
    NSTimeInterval mtime = [attributes[NSFileModificationDate] timeIntervalSince1970];
    if (mtime > 0
        && mtime <= self.lastDiscoveryFileMTime
        && self.discoveryUpdatedAt > 0) {
        return;
    }
    self.lastDiscoveryFileMTime = mtime;
    NSDictionary *payload = [self readJSON:path];
    if (payload.count == 0) {
        return;
    }
    NSTimeInterval updated = [payload[@"updated_at"] doubleValue];
    if (updated <= 0 || updated <= self.discoveryUpdatedAt) {
        return;
    }
    self.discoveryUpdatedAt = updated;
    self.discoveryPayload = payload;
    [self applyDiscoveryPayload];
}

- (void)applyDiscoveryPayload {
    NSDictionary *payload = self.discoveryPayload;
    NSDictionary *source = [payload[@"source"] isKindOfClass:[NSDictionary class]]
        ? payload[@"source"] : @{};
    NSString *title = [source[@"title"] isKindOfClass:[NSString class]]
        ? source[@"title"] : @"";
    NSString *artist = [source[@"artist"] isKindOfClass:[NSString class]]
        ? source[@"artist"] : @"";
    NSString *sourceText = @"等待 Serato D2 歌曲";
    if (title.length > 0) {
        sourceText = artist.length > 0
            ? [NSString stringWithFormat:@"%@ - %@", artist, title]
            : title;
    }
    self.discoverySourceLabel.stringValue = sourceText;
    self.discoverySourceLabel.toolTip = sourceText;
    BOOL showDiscovery = [self.recommendationMode isEqualToString:@"discovery"];
    if (showDiscovery) {
        self.recommendationsScrollView.hidden = YES;
        self.discoveryScrollView.hidden = NO;
    }

    NSArray *suggestions = [payload[@"suggestions"] isKindOfClass:[NSArray class]]
        ? payload[@"suggestions"] : @[];
    [self clearListStack:self.discoveryListStack withMessage:nil];
    if (suggestions.count == 0) {
        NSString *message = [payload[@"message"] isKindOfClass:[NSString class]]
            ? payload[@"message"] : @"";
        [self clearListStack:self.discoveryListStack
                 withMessage:(message.length > 0 ? message : @"等待 Serato D2 歌曲")];
        if (showDiscovery) {
            self.recommendationRangeLabel.stringValue = ConfiguredDiscoveryEnabled()
                ? @"等待歌曲" : @"已关闭";
            self.recommendationRangeLabel.textColor = ConfiguredDiscoveryEnabled()
                ? AppAccentCyan() : AppTextMuted();
        }
        return;
    }
    NSInteger shown = MIN((NSInteger)suggestions.count, 3);
    for (NSInteger index = 0; index < shown; index++) {
        NSDictionary *item = [suggestions[index] isKindOfClass:[NSDictionary class]]
            ? suggestions[index] : @{};
        NSImage *cover = [self coverImageForPath:item[@"cover_path"]];
        DiscoveryRowView *row = [[DiscoveryRowView alloc]
            initWithItem:item
                   index:index
              coverImage:cover
             heartTarget:self
             heartAction:@selector(downloadDiscoverySong:)];
        [self.discoveryListStack addArrangedSubview:row];
        [row.widthAnchor constraintEqualToAnchor:self.discoveryListStack.widthAnchor].active = YES;
    }
    [self.discoveryListStack layoutSubtreeIfNeeded];
    if (showDiscovery) {
        self.recommendationRangeLabel.stringValue =
            [NSString stringWithFormat:@"%@ 首新歌", IntegerText(shown)];
        self.recommendationRangeLabel.textColor = AppAccentCyan();
        [self.discoveryScrollView.contentView scrollToPoint:NSZeroPoint];
        [self.discoveryScrollView reflectScrolledClipView:self.discoveryScrollView.contentView];
    }
}

- (void)applyRecommendationPayload {
    NSDictionary *payload = self.recommendationPayload;
    if ([payload[@"dj_set"] isKindOfClass:[NSDictionary class]]) {
        [self applyDJSetStatus:payload[@"dj_set"]];
    }
    NSArray *decks = [payload[@"decks"] isKindOfClass:[NSArray class]]
        ? payload[@"decks"] : @[];
    NSInteger activeDeck = SafeInteger(payload[@"active_deck"]);
    NSMutableArray<NSString *> *activeParts = [NSMutableArray array];
    for (NSDictionary *deck in decks) {
        if (![deck isKindOfClass:[NSDictionary class]]
            || !SafeBool(deck[@"is_active"])) {
            continue;
        }
        NSDictionary *track = [deck[@"track"] isKindOfClass:[NSDictionary class]]
            ? deck[@"track"] : @{};
        [activeParts addObject:[NSString stringWithFormat:@"%ld:%@:%@",
            (long)SafeInteger(deck[@"deck"]),
            track[@"portable_id"] ?: @"",
            track[@"start_time"] ?: @""]];
    }
    NSString *activeSignature = [activeParts componentsJoinedByString:@"|"];
    if (activeSignature.length > 0
        && ![activeSignature isEqualToString:self.lastActiveLiveDeckSignature]) {
        self.lastLiveBPMChangeAt = Uptime();
    }
    self.lastActiveLiveDeckSignature = activeSignature;
    if (decks.count == 0) {
        [self renderNowPlayingEmpty];
        return;
    }
    NSMutableSet<NSNumber *> *available = [NSMutableSet set];
    for (NSDictionary *deck in decks) {
        if (![deck isKindOfClass:[NSDictionary class]]) continue;
        NSInteger number = SafeInteger(deck[@"deck"]);
        if (number > 0) {
            [available addObject:@(number)];
        }
    }
    BOOL hasDeck2 = [available containsObject:@2];
    if (!self.manualDeckSelection || ![available containsObject:@(self.selectedDeck)]) {
        if (hasDeck2) {
            self.selectedDeck = 2;
        } else if (activeDeck > 0 && [available containsObject:@(activeDeck)]) {
            self.selectedDeck = activeDeck;
        } else {
            self.selectedDeck = SafeInteger(decks.firstObject[@"deck"]);
        }
    }
    [self updateDeckControlWithDecks:decks];
    [self renderSelectedDeck];
}

- (void)updateDeckControlWithDecks:(NSArray *)decks {
    NSMutableSet<NSNumber *> *available = [NSMutableSet set];
    for (NSDictionary *deck in decks) {
        if (![deck isKindOfClass:[NSDictionary class]]) continue;
        NSInteger number = SafeInteger(deck[@"deck"]);
        if (number > 0) {
            [available addObject:@(number)];
        }
    }
    NSInteger selected = -1;
    for (NSInteger index = 0; index < 4; index++) {
        BOOL enabled = [available containsObject:@(index + 1)];
        [self.deckControl setEnabled:enabled forSegment:index];
        if (enabled && index + 1 == self.selectedDeck) {
            selected = index;
        }
    }
    if (selected < 0 && available.count > 0) {
        if ([available containsObject:@2]) {
            selected = 1;
            self.selectedDeck = 2;
        } else {
            for (NSInteger index = 0; index < 4; index++) {
                if ([self.deckControl isEnabledForSegment:index]) {
                    selected = index;
                    self.selectedDeck = index + 1;
                    break;
                }
            }
        }
    }
    self.deckControl.selectedSegment = selected;
}

- (void)clearListStack:(NSStackView *)stack withMessage:(NSString *)message {
    for (NSView *view in [stack.arrangedSubviews copy]) {
        [stack removeArrangedSubview:view];
        [view removeFromSuperview];
    }
    if (message.length > 0) {
        NSTextField *empty = [self labelWithText:message
                                            size:11.5
                                          weight:NSFontWeightRegular
                                           color:[NSColor tertiaryLabelColor]];
        [stack addArrangedSubview:empty];
        [empty.widthAnchor constraintEqualToAnchor:stack.widthAnchor].active = YES;
    }
}

- (void)clearRecommendationListWithMessage:(NSString *)message {
    [self clearListStack:self.recommendationListStack withMessage:message];
}

- (void)addRecommendationItems:(NSArray *)items
                        toStack:(NSStackView *)stack
                          limit:(NSInteger)limit {
    NSInteger shown = MIN((NSInteger)items.count, limit);
    NSInteger sourceDeck = self.selectedDeck > 0 ? self.selectedDeck : 2;
    NSInteger targetDeck = sourceDeck % 2 == 1 ? sourceDeck + 1 : sourceDeck - 1;
    if (targetDeck < 1 || targetDeck > 4) {
        targetDeck = 1;
    }
    for (NSInteger index = 0; index < shown; index++) {
        NSDictionary *item = items[index];
        if (![item isKindOfClass:[NSDictionary class]]) continue;
        NSImage *rowCover = [self coverImageForPath:item[@"cover_path"]];
        NSInteger itemLoadDeck = SafeInteger(item[@"load_target_deck"]);
        if (itemLoadDeck < 1 || itemLoadDeck > 4) {
            itemLoadDeck = targetDeck;
        }
        RecommendationRowView *row = [[RecommendationRowView alloc]
            initWithItem:item
                 coverImage:rowCover
                  target:self
                  action:@selector(recommendationRowClicked:)
            doubleTarget:self
            doubleAction:@selector(recommendationRowDoubleClicked:)
                loadDeck:itemLoadDeck];
        row.feedbackTarget = self;
        row.feedbackGoodAction = @selector(recommendationFeedbackGood:);
        row.feedbackBadAction = @selector(recommendationFeedbackBad:);
        row.feedbackBlockAction = @selector(recommendationFeedbackBlock:);
        [stack addArrangedSubview:row];
        [row.widthAnchor constraintEqualToAnchor:stack.widthAnchor].active = YES;
    }
}

- (void)setNowPlayingCoverImage:(NSImage *)image {
    if (!self.nowPlayingCoverView) {
        return;
    }
    if (image) {
        self.nowPlayingCoverView.image = image;
        self.nowPlayingCoverView.contentTintColor = nil;
        self.nowPlayingCoverView.imageScaling = NSImageScaleAxesIndependently;
    } else {
        NSImage *placeholder = [NSImage imageWithSystemSymbolName:@"music.note"
                                       accessibilityDescription:nil];
        self.nowPlayingCoverView.image = [placeholder imageWithSymbolConfiguration:
            [NSImageSymbolConfiguration configurationWithPointSize:18 weight:NSFontWeightMedium]];
        self.nowPlayingCoverView.contentTintColor = [NSColor tertiaryLabelColor];
        self.nowPlayingCoverView.imageScaling = NSImageScaleProportionallyUpOrDown;
    }
}

- (NSImage *)coverImageForPath:(NSString *)path {
    if (path.length == 0) {
        return nil;
    }
    NSImage *cached = [self.coverCache objectForKey:path];
    if (cached) {
        return cached;
    }
    NSImage *image = [[NSImage alloc] initWithContentsOfFile:path];
    if (image) {
        [self.coverCache setObject:image forKey:path];
    }
    return image;
}

- (void)renderNowPlayingEmpty {
    self.lastRecommendationSignature = @"";
    self.currentTrackFilePath = @"";
    self.currentTrackTitle = @"";
    self.currentTrackArtist = @"";
    self.currentTrackGenre = @"";
    self.currentTrackBPM = 0.0;
    [self refreshCalibrationSummary];
    [self setNowPlayingCoverImage:nil];
    self.nowPlayingTitleLabel.stringValue = @"等待 Serato";
    self.nowPlayingMetaLabel.stringValue = @"";
    self.nowPlayingPlayCountLabel.stringValue = @"";
    self.nowPlayingPlayCountLabel.hidden = YES;
    self.nowPlayingKeyLabel.stringValue = @"--";
    self.nowPlayingKeyLabel.textColor = [NSColor systemGrayColor];
    [self.nowPlayingKeyLabel setFillColor:
        [[NSColor systemGrayColor] colorWithAlphaComponent:0.18]];
    self.nowPlayingBPMLabel.stringValue = @"-- BPM";
    self.nowPlayingBPMLabel.textColor = [NSColor systemGrayColor];
    [self.nowPlayingBPMLabel setFillColor:
        [[NSColor systemGrayColor] colorWithAlphaComponent:0.18]];
    self.beatgridButton.enabled = NO;
    if (!self.beatgridInFlight) {
        self.beatgridResultLabel.stringValue = @"未分析";
    }
    BOOL showDiscovery = [self.recommendationMode isEqualToString:@"discovery"];
    self.recommendationsScrollView.hidden = showDiscovery;
    self.discoveryScrollView.hidden = !showDiscovery;
    if (showDiscovery) {
        if (!ConfiguredDiscoveryEnabled()) {
            self.recommendationRangeLabel.stringValue = @"已关闭";
            self.recommendationRangeLabel.textColor = AppTextMuted();
        } else {
            NSInteger discoveryCount = [self.discoveryPayload[@"suggestions"] count];
            self.recommendationRangeLabel.stringValue = discoveryCount > 0
                ? [NSString stringWithFormat:@"%@ 首新歌",
                   IntegerText(discoveryCount)]
                : @"等待歌曲";
            self.recommendationRangeLabel.textColor = AppAccentCyan();
        }
    } else {
        self.recommendationRangeLabel.stringValue =
            [self.recommendationMode isEqualToString:@"same"] ? @"±5 BPM" : @"--";
        self.recommendationRangeLabel.textColor = [self.recommendationMode isEqualToString:@"same"]
            ? AppTextSecondary() : AppAccentCyan();
        [self clearRecommendationListWithMessage:@"等待 Serato"];
    }
}

- (void)renderSelectedDeck {
    NSArray *decks = [self.recommendationPayload[@"decks"] isKindOfClass:[NSArray class]]
        ? self.recommendationPayload[@"decks"] : @[];
    NSDictionary *selected = nil;
    for (NSDictionary *deck in decks) {
        if ([deck isKindOfClass:[NSDictionary class]]
            && SafeInteger(deck[@"deck"]) == self.selectedDeck) {
            selected = deck;
            break;
        }
    }
    if (!selected) {
        [self renderNowPlayingEmpty];
        return;
    }
    NSDictionary *track = [selected[@"track"] isKindOfClass:[NSDictionary class]]
        ? selected[@"track"] : @{};
    NSString *contextKey = [NSString stringWithFormat:@"%ld|%@|%@",
        (long)self.selectedDeck,
        track[@"portable_id"] ?: track[@"file_path"] ?: @"",
        track[@"start_time"] ?: @""];
    if (![contextKey isEqualToString:self.recommendationContextKey]) {
        self.recommendationContextKey = contextKey;
        if (!self.consumedRecommendationByContext[contextKey]) {
            if (self.consumedRecommendationByContext.count >= 32) {
                [self.consumedRecommendationByContext removeAllObjects];
            }
            self.consumedRecommendationByContext[contextKey] =
                [NSMutableSet set];
        }
    }
    NSArray *items = [selected[@"recommendations"] isKindOfClass:[NSArray class]]
        ? selected[@"recommendations"] : @[];
    NSArray *rampItems = [selected[@"ramp_recommendations"] isKindOfClass:[NSArray class]]
        ? selected[@"ramp_recommendations"] : @[];
    double rampMin = SafeDouble(selected[@"ramp_bpm_min"]);
    double rampMax = SafeDouble(selected[@"ramp_bpm_max"]);
    BOOL showSameBPM = [self.recommendationMode isEqualToString:@"same"];
    BOOL showDiscovery = [self.recommendationMode isEqualToString:@"discovery"];
    NSArray *activeItems = showDiscovery ? @[] : (showSameBPM ? items : rampItems);
    NSSet<NSString *> *consumed =
        self.consumedRecommendationByContext[self.recommendationContextKey];
    if (!showDiscovery && consumed.count > 0) {
        NSMutableArray *visible = [NSMutableArray array];
        for (NSDictionary *item in activeItems) {
            if (![item isKindOfClass:[NSDictionary class]]) {
                continue;
            }
            NSString *path = [item[@"file_path"] isKindOfClass:[NSString class]]
                ? item[@"file_path"] : @"";
            if (path.length == 0
                || ![consumed containsObject:path]) {
                [visible addObject:item];
            }
        }
        activeItems = visible;
    }
    NSString *rangeText = showSameBPM
        ? @"±5 BPM"
        : ((rampMin > 0.0 && rampMax > rampMin)
            ? FormatBPMRange(rampMin, rampMax)
            : @"--");

    NSMutableString *signature = [NSMutableString stringWithFormat:@"%@|%ld|%@|%@|",
                                  self.recommendationMode ?: @"ramp",
                                  (long)self.selectedDeck,
                                  track[@"portable_id"] ?: @"",
                                  track[@"start_time"] ?: @""];
    [signature appendFormat:@"%@|%@|%@|%@|%@|%@|%@|%@|%@|%@|",
                            track[@"display_title"] ?: @"",
                            track[@"artist"] ?: @"",
                            track[@"album"] ?: @"",
                            track[@"bpm"] ?: @"",
                            track[@"camelot"] ?: @"",
                            track[@"key"] ?: @"",
                            track[@"play_count"] ?: @"",
                            track[@"cover_path"] ?: @"",
                            track[@"energy"] ?: @"",
                            track[@"style_display"] ?: @""];
    [signature appendFormat:@"%@|", rangeText ?: @"--"];
    for (NSDictionary *item in activeItems) {
        if (![item isKindOfClass:[NSDictionary class]]) continue;
        [signature appendFormat:@"%@|%@|%@|%@|%@|%@|%@|%@|%@|%@|%@|%@|%@|",
                                item[@"file_path"] ?: @"",
                                item[@"display_title"] ?: @"",
                                item[@"artist"] ?: @"",
                                item[@"effective_bpm"] ?: @"",
                                item[@"camelot"] ?: @"",
                                item[@"key_label"] ?: @"",
                                item[@"bpm_label"] ?: @"",
                                item[@"ramp_step_bpm"] ?: @"",
                                item[@"style_display"] ?: @"",
                                item[@"energy_trend_label"] ?: @"",
                                item[@"play_count"] ?: @"",
                                item[@"match"] ?: @"",
                                item[@"reason"] ?: @""];
    }
    if ([signature isEqualToString:self.lastRecommendationSignature]) {
        BOOL canAnalyze = self.currentTrackFilePath.length > 0
            && [[NSFileManager defaultManager] fileExistsAtPath:self.currentTrackFilePath]
            && !self.beatgridInFlight;
        self.beatgridButton.enabled = canAnalyze;
        return;
    }
    self.lastRecommendationSignature = signature;

    NSString *title = [track[@"display_title"] isKindOfClass:[NSString class]]
        ? track[@"display_title"]
        : ([track[@"title"] isKindOfClass:[NSString class]] ? track[@"title"] : @"");
    NSString *artist = [track[@"artist"] isKindOfClass:[NSString class]] ? track[@"artist"] : @"";
    NSString *album = [track[@"album"] isKindOfClass:[NSString class]] ? track[@"album"] : @"";
    self.nowPlayingTitleLabel.stringValue = title.length > 0 ? title : @"未知曲目";
    self.nowPlayingTitleLabel.toolTip = self.nowPlayingTitleLabel.stringValue;
    if (artist.length > 0 && album.length > 0) {
        self.nowPlayingMetaLabel.stringValue = [NSString stringWithFormat:@"%@ · %@", artist, album];
    } else {
        self.nowPlayingMetaLabel.stringValue = artist.length > 0 ? artist : album;
    }
    self.nowPlayingMetaLabel.toolTip = self.nowPlayingMetaLabel.stringValue;
    NSImage *coverImage = [self coverImageForPath:track[@"cover_path"]];
    [self setNowPlayingCoverImage:coverImage];
    NSInteger playCount = SafeInteger(track[@"play_count"]);
    self.nowPlayingPlayCountLabel.stringValue = [NSString stringWithFormat:@"播放 %ld 次", (long)playCount];
    self.nowPlayingPlayCountLabel.hidden = NO;

    NSInteger keyNumber = SafeInteger(track[@"camelot_number"]);
    NSString *camelot = [track[@"camelot"] isKindOfClass:[NSString class]] ? track[@"camelot"] : @"";
    NSString *keyText = camelot.length > 0
        ? camelot
        : ([track[@"key"] isKindOfClass:[NSString class]] ? track[@"key"] : @"");
    self.nowPlayingKeyLabel.stringValue = keyText.length > 0 ? keyText : @"--";
    NSColor *keyColor = keyNumber > 0 ? CamelotKeyColor(keyNumber) : [NSColor systemGrayColor];
    self.nowPlayingKeyLabel.textColor = keyColor;
    [self.nowPlayingKeyLabel setFillColor:[keyColor colorWithAlphaComponent:0.20]];

    double bpm = SafeDouble(track[@"bpm"]);
    self.nowPlayingBPMLabel.stringValue = FormatBPMLabel(bpm);
    self.nowPlayingBPMLabel.textColor = AppAccentCyan();
    [self.nowPlayingBPMLabel setFillColor:
        [AppAccentCyan() colorWithAlphaComponent:0.22]];

    NSString *previousPath = self.currentTrackFilePath ?: @"";
    NSString *filePath = [track[@"file_path"] isKindOfClass:[NSString class]]
        ? track[@"file_path"] : @"";
    self.currentTrackFilePath = filePath;
    self.currentTrackTitle = title ?: @"";
    self.currentTrackArtist = artist ?: @"";
    self.currentTrackGenre = [track[@"genre"] isKindOfClass:[NSString class]]
        ? track[@"genre"] : @"";
    self.currentTrackBPM = bpm;
    [self refreshCalibrationSummary];
    if (![previousPath isEqualToString:filePath] && !self.beatgridInFlight) {
        self.beatgridResultLabel.stringValue = @"未分析";
    }
    BOOL canAnalyze = filePath.length > 0
        && [[NSFileManager defaultManager] fileExistsAtPath:filePath]
        && !self.beatgridInFlight;
    self.beatgridButton.enabled = canAnalyze;

    self.recommendationsScrollView.hidden = showDiscovery;
    self.discoveryScrollView.hidden = !showDiscovery;
    if (showDiscovery) {
        if (!ConfiguredDiscoveryEnabled()) {
            self.recommendationRangeLabel.stringValue = @"已关闭";
            self.recommendationRangeLabel.textColor = AppTextMuted();
        } else {
            NSInteger discoveryCount = [self.discoveryPayload[@"suggestions"] count];
            self.recommendationRangeLabel.stringValue = discoveryCount > 0
                ? [NSString stringWithFormat:@"%@ 首新歌",
                   IntegerText(discoveryCount)]
                : @"等待歌曲";
            self.recommendationRangeLabel.textColor = AppAccentCyan();
        }
        return;
    }

    self.recommendationRangeLabel.stringValue = rangeText;
    self.recommendationRangeLabel.textColor = showSameBPM
        ? AppTextSecondary()
        : AppAccentCyan();
    NSString *payloadMode = self.recommendationPayload[@"recommendation_mode"];
    BOOL payloadReady = [payloadMode isEqualToString:@"both"]
        || [payloadMode isEqualToString:self.recommendationMode];
    [self clearRecommendationListWithMessage:nil];
    if (activeItems.count == 0) {
        NSString *emptyMessage = payloadReady
            ? (showSameBPM ? @"暂无同 BPM 推荐" : @"暂无可平滑递增歌曲")
            : @"正在计算…";
        [self clearRecommendationListWithMessage:emptyMessage];
    } else {
        [self addRecommendationItems:activeItems
                             toStack:self.recommendationListStack
                               limit:(showSameBPM ? 20 : 5)];
    }
    [self.recommendationListStack layoutSubtreeIfNeeded];
    NSView *document = self.recommendationsScrollView.documentView;
    [document layoutSubtreeIfNeeded];
    [self.recommendationsScrollView.contentView scrollToPoint:NSZeroPoint];
    [self.recommendationsScrollView reflectScrolledClipView:self.recommendationsScrollView.contentView];
}

- (void)recommendationRowClicked:(RecommendationRowView *)row {
    if (row.filePath.length == 0) {
        return;
    }
    NSPasteboard *pasteboard = [NSPasteboard generalPasteboard];
    [pasteboard clearContents];
    [pasteboard setString:row.filePath forType:NSPasteboardTypeString];
    [pasteboard setString:[[NSURL fileURLWithPath:row.filePath] absoluteString]
                   forType:NSPasteboardTypeFileURL];
    [self showToast:@"已复制路径"];
}

- (void)recommendationRowDoubleClicked:(RecommendationRowView *)row {
    if (self.recommendationLoadInFlight) {
        return;
    }
    NSInteger sourceDeck = self.selectedDeck > 0 ? self.selectedDeck : 2;
    NSInteger targetDeck = sourceDeck % 2 == 1 ? sourceDeck + 1 : sourceDeck - 1;
    if (row.loadDeck > 0) {
        targetDeck = row.loadDeck;
    }
    if (targetDeck < 1 || targetDeck > 4 || row.filePath.length == 0) {
        return;
    }
    if (![[NSFileManager defaultManager] fileExistsAtPath:row.filePath]) {
        [self showAlert:@"推荐歌曲文件不存在"
             informative:@"歌曲可能已被移动或删除，请刷新推荐。"];
        return;
    }
    if (![SeratoUIAutomation isSeratoRunning]) {
        [self showToast:@"请先打开 Serato DJ Pro"];
        return;
    }
    if (![SeratoUIAutomation hasAccessibilityPermission]) {
        [self showAlert:@"需要开启辅助功能权限"
             informative:@"双击直接加载到 Deck 需要“辅助功能”权限。"];
        return;
    }

    NSString *filePath = [row.filePath copy];
    self.recommendationLoadInFlight = YES;
    [self showToast:[NSString stringWithFormat:@"正在加载到 D%ld（不播放）…",
                     (long)targetDeck]];
    __weak AppDelegate *weakSelf = self;
    dispatch_async(self.uiAutomationQueue, ^{
        AppDelegate *strongSelf = weakSelf;
        if (!strongSelf) return;
        NSString *loadError = nil;
        BOOL loaded = [SeratoUIAutomation loadTrackFromFilePath:filePath
                                                        toDeck:targetDeck
                                                         error:&loadError];
        dispatch_async(dispatch_get_main_queue(), ^{
            AppDelegate *mainSelf = weakSelf;
            if (!mainSelf) return;
            mainSelf.recommendationLoadInFlight = NO;
            if (loaded) {
                NSString *contextKey = mainSelf.recommendationContextKey;
                NSMutableSet<NSString *> *consumed =
                    mainSelf.consumedRecommendationByContext[contextKey];
                if (!consumed) {
                    if (mainSelf.consumedRecommendationByContext.count >= 32) {
                        [mainSelf.consumedRecommendationByContext removeAllObjects];
                    }
                    consumed = [NSMutableSet set];
                    mainSelf.consumedRecommendationByContext[contextKey] = consumed;
                }
                [consumed addObject:filePath];
                [mainSelf renderSelectedDeck];
                [mainSelf showToast:[NSString stringWithFormat:
                    @"已加载到 D%ld · 未播放", (long)targetDeck]];
            } else {
                [mainSelf showAlert:[NSString stringWithFormat:
                    @"无法加载到 D%ld", (long)targetDeck]
                        informative:loadError ?: @"未能把歌曲拖入目标 Deck"];
            }
        });
    });
}

- (void)recommendationFeedbackGood:(NSMenuItem *)sender {
    [self submitRecommendationFeedback:sender.representedObject action:@"good"];
}

- (void)recommendationFeedbackBad:(NSMenuItem *)sender {
    [self submitRecommendationFeedback:sender.representedObject action:@"bad"];
}

- (void)recommendationFeedbackBlock:(NSMenuItem *)sender {
    [self submitRecommendationFeedback:sender.representedObject action:@"block"];
}

- (void)submitRecommendationFeedback:(NSDictionary *)item
                              action:(NSString *)action {
    if (![item isKindOfClass:[NSDictionary class]]) {
        return;
    }
    NSString *fromIdentity = [item[@"from_identity"] isKindOfClass:[NSString class]]
        ? item[@"from_identity"] : @"";
    NSString *toIdentity = [item[@"identity"] isKindOfClass:[NSString class]]
        ? item[@"identity"] : @"";
    if (fromIdentity.length == 0 || toIdentity.length == 0) {
        [self showToast:@"这首歌暂时不能记录反馈"];
        return;
    }
    NSString *fromTitle = [item[@"from_title"] isKindOfClass:[NSString class]]
        ? item[@"from_title"] : @"";
    NSString *toTitle = [item[@"title"] isKindOfClass:[NSString class]]
        ? item[@"title"] : @"";
    NSString *filePath = [item[@"file_path"] isKindOfClass:[NSString class]]
        ? item[@"file_path"] : @"";
    __weak AppDelegate *weakSelf = self;
    dispatch_async(self.workerQueue, ^{
        AppDelegate *strongSelf = weakSelf;
        if (!strongSelf) return;
        NSString *output = nil;
        NSString *error = nil;
        NSInteger code = [strongSelf runPythonScript:ProjectPath(@"recommendation_feedback.py")
                                           arguments:@[
                                               @"record",
                                               @"--from-identity", fromIdentity,
                                               @"--to-identity", toIdentity,
                                               @"--action", action,
                                               @"--from-title", fromTitle,
                                               @"--to-title", toTitle,
                                           ]
                                              output:&output
                                               error:&error];
        NSDictionary *payload = [strongSelf dictionaryFromOutput:output];
        dispatch_async(dispatch_get_main_queue(), ^{
            AppDelegate *mainSelf = weakSelf;
            if (!mainSelf) return;
            if (code != 0 || ![payload[@"ok"] boolValue]) {
                [mainSelf showToast:@"推荐反馈保存失败"];
                return;
            }
            if (![action isEqualToString:@"good"] && filePath.length > 0) {
                NSString *contextKey = mainSelf.recommendationContextKey;
                NSMutableSet<NSString *> *consumed =
                    mainSelf.consumedRecommendationByContext[contextKey];
                if (!consumed) {
                    consumed = [NSMutableSet set];
                    mainSelf.consumedRecommendationByContext[contextKey] = consumed;
                }
                [consumed addObject:filePath];
                [mainSelf renderSelectedDeck];
            }
            [mainSelf writeJSON:ProjectPath(@"state/recommendation_refresh.json")
                          value:@{@"requested_at": @([[NSDate date] timeIntervalSince1970])}];
            NSString *message = [action isEqualToString:@"good"]
                ? @"已记录：这个衔接不错"
                : ([action isEqualToString:@"bad"]
                    ? @"已记录：不太适合这个衔接"
                    : @"已记录：以后不再推荐这个衔接");
            [mainSelf showToast:message];
        });
    });
}

- (void)runBeatgridForCurrentTrack:(id)sender {
    if (self.beatgridInFlight) {
        return;
    }
    NSString *filePath = self.currentTrackFilePath ?: @"";
    if (filePath.length == 0
        || ![[NSFileManager defaultManager] fileExistsAtPath:filePath]) {
        [self showAlert:@"没有可分析的曲目" informative:@"请先在 Serato 中装载当前曲目。"];
        return;
    }
    NSString *analysisPython = [self analysisPythonPath];
    if (!analysisPython) {
        [self showAlert:@"变速分析环境未安装"
             informative:@"项目中的 .venv-analysis 不存在，无法运行 beatgrid.py。"];
        return;
    }

    BOOL active = NO;
    NSArray *decks = [self.recommendationPayload[@"decks"] isKindOfClass:[NSArray class]]
        ? self.recommendationPayload[@"decks"] : @[];
    for (NSDictionary *deck in decks) {
        if ([deck isKindOfClass:[NSDictionary class]]
            && SafeInteger(deck[@"deck"]) == self.selectedDeck) {
            active = SafeBool(deck[@"is_active"]);
            break;
        }
    }
    if (active) {
        NSAlert *alert = [[NSAlert alloc] init];
        alert.alertStyle = NSAlertStyleWarning;
        alert.messageText = @"当前曲目正在 Deck 上使用";
        alert.informativeText =
            @"写入动态 Beatgrid 后，请退出当前 Deck 并重新载入该曲目（或重启 Serato）以读取新网格。\n\n是否继续？";
        [alert addButtonWithTitle:@"继续分析"];
        [alert addButtonWithTitle:@"取消"];
        if ([alert runModal] != NSAlertFirstButtonReturn) {
            return;
        }
    }

    self.beatgridInFlight = YES;
    self.beatgridButton.enabled = NO;
    self.beatgridButton.title = @"分析中…";
    self.beatgridResultLabel.stringValue = @"正在分析…";
    self.beatgridResultLabel.textColor = AppAccentCyan();

    NSTask *task = [[NSTask alloc] init];
    task.executableURL = [NSURL fileURLWithPath:analysisPython];
    task.arguments = @[
        @"-B",
        ProjectPath(@"beatgrid.py"),
        @"--analyze",
        filePath,
        @"--json",
    ];
    task.currentDirectoryURL = [NSURL fileURLWithPath:ProjectPath(@"")];
    task.environment = [self pythonEnvironment];
    NSPipe *pipe = [NSPipe pipe];
    task.standardOutput = pipe;
    task.standardError = [self logHandleNamed:@"beatgrid.log"];
    self.beatgridTask = task;
    __weak AppDelegate *weakSelf = self;
    task.terminationHandler = ^(NSTask *finishedTask) {
        NSData *data = [[pipe fileHandleForReading] readDataToEndOfFile];
        NSString *text = [[NSString alloc] initWithData:data encoding:NSUTF8StringEncoding] ?: @"";
        dispatch_async(dispatch_get_main_queue(), ^{
            AppDelegate *strongSelf = weakSelf;
            if (!strongSelf) return;
            [strongSelf finishBeatgridWithOutput:text
                                        exitCode:finishedTask.terminationStatus];
        });
    };
    NSError *launchError = nil;
    if (![task launchAndReturnError:&launchError]) {
        self.beatgridTask = nil;
        [self finishBeatgridWithOutput:launchError.localizedDescription ?: @"启动失败"
                              exitCode:-1];
    }
}

- (void)finishBeatgridWithOutput:(NSString *)output exitCode:(NSInteger)exitCode {
    self.beatgridTask = nil;
    self.beatgridInFlight = NO;
    self.beatgridButton.title = @"分析当前曲目";
    BOOL canAnalyze = self.currentTrackFilePath.length > 0
        && [[NSFileManager defaultManager] fileExistsAtPath:self.currentTrackFilePath];
    self.beatgridButton.enabled = canAnalyze;

    NSDictionary *payload = [self dictionaryFromOutput:output];
    if (exitCode == 0 && [payload[@"ok"] boolValue]) {
        NSString *reason = [payload[@"reason"] isKindOfClass:[NSString class]]
            ? payload[@"reason"] : @"";
        if ([payload[@"written"] boolValue]) {
            double minBPM = [payload[@"bpm_min"] doubleValue];
            double maxBPM = [payload[@"bpm_max"] doubleValue];
            NSInteger markers = [payload[@"markers"] integerValue];
            self.beatgridResultLabel.stringValue = [NSString stringWithFormat:
                @"已写入 · %.1f–%.1f BPM · %ld 个标记",
                minBPM, maxBPM, (long)markers];
            self.beatgridResultLabel.textColor = AppAccentGreen();
            [self showAlert:@"变速 Beatgrid 已写入"
                 informative:[NSString stringWithFormat:
                    @"动态 BPM：%.1f–%.1f\nBeatgrid 标记：%ld 个\n\n"
                    @"退出当前 Deck 并重新载入该曲目后生效。",
                    minBPM, maxBPM, (long)markers]];
        } else if ([reason isEqualToString:@"constant_tempo"]) {
            double avgBPM = [payload[@"bpm_avg"] doubleValue];
            self.beatgridResultLabel.stringValue = [NSString stringWithFormat:
                @"稳定 %.1f BPM · 未修改", avgBPM];
            self.beatgridResultLabel.textColor = [NSColor secondaryLabelColor];
            [self showToast:@"稳定 BPM，无需修改"];
        } else if ([reason isEqualToString:@"not_analyzed_by_serato"]) {
            self.beatgridResultLabel.stringValue = @"需先由 Serato 分析该曲目";
            self.beatgridResultLabel.textColor = AppAccentAmber();
            [self showToast:@"请先用 Serato 分析该曲目"];
        } else {
            self.beatgridResultLabel.stringValue = @"未写入";
            self.beatgridResultLabel.textColor = AppAccentAmber();
            [self showToast:@"未写入 Beatgrid"];
        }
        return;
    }
    NSString *error = [payload[@"error"] isKindOfClass:[NSString class]]
        ? payload[@"error"]
        : ([payload[@"reason"] isKindOfClass:[NSString class]]
            ? payload[@"reason"] : output);
    self.beatgridResultLabel.stringValue = @"分析失败";
    self.beatgridResultLabel.textColor = [NSColor systemRedColor];
    [self showAlert:@"变速 Beatgrid 分析失败"
         informative:error.length > 0 ? error : @"未知错误"];
}

- (void)applyStorageReport:(NSDictionary *)report {
    BOOL keepToolsAtTop = self.tabControl.selectedSegment == 1;
    if (keepToolsAtTop) {
        NSRect clip = self.scrollView.contentView.bounds;
        CGFloat top = MAX(0, NSMaxY(self.documentView.bounds) - clip.size.height);
        keepToolsAtTop = fabs(clip.origin.y - top) < 8.0;
    }
    NSDictionary *serato = report[@"serato"];
    if ([serato isKindOfClass:[NSDictionary class]]) {
        long long tracks = [serato[@"total_tracks"] longLongValue];
        long long bytes = [serato[@"total_bytes"] longLongValue];
        BOOL available = [serato[@"available"] boolValue];
        self.seratoSummaryLabel.stringValue = [NSString stringWithFormat:@"%@ 首 · %@",
                                               IntegerText(tracks), FormatBytes(bytes)];
        if (!available) {
            NSString *databasePath = [serato[@"path"] isKindOfClass:[NSString class]]
                ? serato[@"path"] : V2SeratoLibraryDatabasePath();
            self.seratoOfflineLabel.hidden = NO;
            self.seratoOfflineLabel.stringValue = [NSString stringWithFormat:
                @"未检测到 Serato 曲库：%@",
                [databasePath stringByAbbreviatingWithTildeInPath]];
            self.seratoOfflineLabel.toolTip = databasePath;
        } else {
            self.seratoOfflineLabel.hidden = YES;
        }

        for (NSView *view in [self.seratoFolderStack.arrangedSubviews copy]) {
            [self.seratoFolderStack removeArrangedSubview:view];
            [view removeFromSuperview];
        }
        NSArray *folders = serato[@"folders"];
        if (![folders isKindOfClass:[NSArray class]]) {
            folders = @[];
        }
        NSInteger shown = MIN((NSInteger)folders.count, 3);
        for (NSInteger index = 0; index < shown; index++) {
            NSDictionary *folder = folders[index];
            if (![folder isKindOfClass:[NSDictionary class]]) continue;
            NSString *path = [folder[@"path"] isKindOfClass:[NSString class]] ? folder[@"path"] : @"";
            NSTextField *pathLabel = [self pathLabelWithText:path];
            pathLabel.textColor = [NSColor secondaryLabelColor];
            NSTextField *detail = [self labelWithText:[NSString stringWithFormat:@"%@ 首 · %@",
                                                       IntegerText([folder[@"tracks"] longLongValue]),
                                                       FormatBytes([folder[@"bytes"] longLongValue])]
                                               size:10.5
                                             weight:NSFontWeightMedium
                                              color:AppTextSecondary()];
            detail.alignment = NSTextAlignmentRight;
            [detail setContentHuggingPriority:NSLayoutPriorityRequired forOrientation:NSLayoutConstraintOrientationHorizontal];
            NSStackView *row = [self horizontalStackWithViews:@[pathLabel, detail] spacing:12];
            [self.seratoFolderStack addArrangedSubview:row];
            [row.widthAnchor constraintEqualToAnchor:self.seratoFolderStack.widthAnchor].active = YES;
        }
        if (folders.count > (NSUInteger)shown) {
            NSTextField *more = [self labelWithText:[NSString stringWithFormat:@"另有 %@ 个目录",
                                                     IntegerText((long long)((NSInteger)folders.count - shown))]
                                               size:10.5
                                             weight:NSFontWeightRegular
                                              color:AppTextMuted()];
            [self.seratoFolderStack addArrangedSubview:more];
        }
    }

    NSDictionary *netease = report[@"netease"];
    if ([netease isKindOfClass:[NSDictionary class]]) {
        long long sourceBytes = [netease[@"source_bytes"] longLongValue];
        long long folderBytes = [netease[@"folder_bytes"] longLongValue];
        long long sourceCount = [netease[@"source_count"] longLongValue];
        self.neteaseSummaryLabel.stringValue = [NSString stringWithFormat:@"%@ 个文件",
                                                IntegerText(sourceCount)];
        NSString *folderSize = FormatBytes(folderBytes);
        NSString *deletableSize = FormatBytes(sourceBytes);
        self.neteaseDirectorySizeLabel.stringValue = folderSize;
        self.neteaseDeletableSizeLabel.stringValue = deletableSize;
        self.neteaseDirectorySizeLabel.accessibilityLabel = [NSString stringWithFormat:
            @"转换前歌曲文件目录大小 %@", folderSize];
        self.neteaseDeletableSizeLabel.accessibilityLabel = [NSString stringWithFormat:
            @"可删除大小 %@", deletableSize];
        self.deleteSourceButton.enabled = sourceCount > 0 && !self.uiBatchRunning && !self.usbExportInFlight;
    }

    [self applyRecentTracks:report[@"recent_tracks"]];
    if (keepToolsAtTop) {
        dispatch_async(dispatch_get_main_queue(), ^{
            [self scrollContentToTop];
        });
    }
}

- (void)applyRecentTracks:(NSArray *)tracks {
    for (NSView *view in [self.recentStack.arrangedSubviews copy]) {
        [self.recentStack removeArrangedSubview:view];
        [view removeFromSuperview];
    }
    if (![tracks isKindOfClass:[NSArray class]] || tracks.count == 0) {
        NSTextField *empty = [self labelWithText:@"暂无转换记录"
                                            size:12
                                          weight:NSFontWeightRegular
                                           color:[NSColor tertiaryLabelColor]];
        [self.recentStack addArrangedSubview:empty];
        return;
    }
    NSInteger shown = MIN((NSInteger)tracks.count, 4);
    for (NSInteger index = 0; index < shown; index++) {
        NSDictionary *track = tracks[index];
        if (![track isKindOfClass:[NSDictionary class]]) continue;
        NSString *title = [track[@"title"] isKindOfClass:[NSString class]] ? track[@"title"] : @"";
        NSString *artist = [track[@"artist"] isKindOfClass:[NSString class]] ? track[@"artist"] : @"";
        NSString *display = artist.length > 0
            ? [NSString stringWithFormat:@"%@ — %@", title, artist]
            : title;
        NSTextField *titleLabel = [self labelWithText:display
                                                 size:11
                                               weight:NSFontWeightMedium
                                                color:[NSColor labelColor]];
        [titleLabel setContentCompressionResistancePriority:NSLayoutPriorityDefaultLow
                                           forOrientation:NSLayoutConstraintOrientationHorizontal];
        NSTimeInterval created = [track[@"created"] doubleValue];
        NSDate *date = created > 0 ? [NSDate dateWithTimeIntervalSince1970:created] : [NSDate date];
        NSTextField *dateLabel = [self labelWithText:[self.dateFormatter stringFromDate:date]
                                                size:10
                                              weight:NSFontWeightRegular
                                               color:[NSColor tertiaryLabelColor]];
        [dateLabel setContentHuggingPriority:NSLayoutPriorityRequired
                                forOrientation:NSLayoutConstraintOrientationHorizontal];
        NSStackView *row = [self horizontalStackWithViews:@[titleLabel, dateLabel] spacing:12];
        [self.recentStack addArrangedSubview:row];
        [row.widthAnchor constraintEqualToAnchor:self.recentStack.widthAnchor].active = YES;
    }
}

#pragma mark - Main switch

- (void)beginOnboardingIfNeeded {
    if (!AppConfigurationIsComplete()) {
        [self setPhaseTitle:@"首次配置"
                     detail:@"点击右上角设置，确认歌曲目录和 Crate；Serato 会自动检测"
                      color:AppAccentAmber()
                       busy:NO];
        [self showSettings:nil];
        return;
    }
    [self continueAfterConfiguration];
}

- (void)continueAfterConfiguration {
    if (![self automationPermissionsReady]) {
        [self promptForPermissionsIfNeeded];
        return;
    }
    [self startConfiguredServices];
}

- (void)startConfiguredServices {
    if (self.configuredServicesStarted || !AppConfigurationIsComplete()) {
        return;
    }
    self.configuredServicesStarted = YES;
    self.autoEnabled = YES;
    self.autoSwitch.state = NSControlStateValueOn;
    [self startRecommender];
    [self applyDiscoveryAvailability];
    [self enableAutomationAtLaunch];
}

- (void)restartConfiguredServices {
    self.configuredServicesStarted = NO;
    self.autoEnabled = NO;
    self.autoSwitch.state = NSControlStateValueOff;
    [self stopWatcher];
    [self stopRecommender];
    [self stopDiscoveryWatcher];
    [self refreshStorageReport];
    [self refreshUI];
    [self continueAfterConfiguration];
}

- (void)showSettings:(id)sender {
    if (!self.settingsWindowController) {
        __weak AppDelegate *weakSelf = self;
        self.settingsWindowController =
            [[CrateFlowSettingsWindowController alloc] initWithCompletion:^{
                AppDelegate *strongSelf = weakSelf;
                if (!strongSelf) return;
                strongSelf.settingsWindowController = nil;
                [strongSelf restartConfiguredServices];
            }];
    }
    self.settingsWindowController.hostWindow = self.window;
    [self.settingsWindowController showSettings];
}

- (void)applyDiscoveryAvailability {
    BOOL modeShowsDiscovery = [self.recommendationMode isEqualToString:@"discovery"];
    if (modeShowsDiscovery) {
        self.recommendationsScrollView.hidden = YES;
        self.discoveryScrollView.hidden = NO;
    }
    if (ConfiguredDiscoveryEnabled()) {
        [self startDiscoveryWatcher];
        if (self.discoveryPayload.count == 0 && self.discoverySourceLabel) {
            self.discoverySourceLabel.stringValue = @"等待 Serato D2 歌曲";
            [self clearListStack:self.discoveryListStack
                      withMessage:@"等待 Serato D2 歌曲"];
            if (modeShowsDiscovery) {
                self.recommendationRangeLabel.stringValue = @"等待歌曲";
                self.recommendationRangeLabel.textColor = AppAccentCyan();
            }
        }
        return;
    }
    [self stopDiscoveryWatcher];
    self.discoveryPayload = @{};
    self.discoveryUpdatedAt = 0;
    if (self.discoverySourceLabel) {
        self.discoverySourceLabel.stringValue = @"新歌发现已关闭";
    }
    if (self.discoveryListStack) {
        [self clearListStack:self.discoveryListStack
                  withMessage:@"在右上角设置中启用后，才会联网推荐和下载新歌。"];
    }
    if (modeShowsDiscovery) {
        self.recommendationRangeLabel.stringValue = @"已关闭";
        self.recommendationRangeLabel.textColor = AppTextMuted();
    }
}

- (BOOL)automationPermissionsReady {
    return [SeratoUIAutomation hasAccessibilityPermission]
        && [SeratoUIAutomation hasScreenCapturePermission];
}

- (void)promptForPermissionsIfNeeded {
    if ([self automationPermissionsReady]) {
        if (!self.configuredServicesStarted) {
            [self startConfiguredServices];
        }
        return;
    }
    self.didPromptForPermissions = YES;
    if (!self.permissionsWindowController) {
        __weak AppDelegate *weakSelf = self;
        self.permissionsWindowController =
            [[CrateFlowPermissionsWindowController alloc] initWithCompletion:^{
                AppDelegate *strongSelf = weakSelf;
                if (!strongSelf) return;
                strongSelf.permissionsWindowController = nil;
                [strongSelf startConfiguredServices];
            }];
    }
    [self setPhaseTitle:@"需要一次性权限"
                 detail:@"请按引导完成辅助功能和屏幕录制授权"
                  color:[NSColor systemOrangeColor]
                   busy:YES];
    [self.permissionsWindowController showPermissions];
}

- (void)enableAutomationAtLaunch {
    if (!AppConfigurationIsComplete()) {
        self.autoEnabled = NO;
        self.autoSwitch.state = NSControlStateValueOff;
        [self showSettings:nil];
        return;
    }
    if (![self automationPermissionsReady]) {
        self.autoEnabled = NO;
        self.autoSwitch.state = NSControlStateValueOff;
        [self promptForPermissionsIfNeeded];
        return;
    }
    self.autoEnabled = YES;
    self.autoSwitch.state = NSControlStateValueOn;
    [self stopWatcher];
    if (![self startWatcher]) {
        self.autoEnabled = NO;
        self.autoSwitch.state = NSControlStateValueOff;
        return;
    }
    [self updateIdleStatus];
    [self tick];
}

- (void)autoSwitchChanged:(id)sender {
    if (self.autoSwitch.state == NSControlStateValueOn) {
        if (!AppConfigurationIsComplete()) {
            self.autoSwitch.state = NSControlStateValueOff;
            [self showSettings:nil];
            return;
        }
        if (![self automationPermissionsReady]) {
            self.autoSwitch.state = NSControlStateValueOff;
            [self promptForPermissionsIfNeeded];
            return;
        }
        [self stopWatcher];
        if (![self startWatcher]) {
            self.autoSwitch.state = NSControlStateValueOff;
            self.autoEnabled = NO;
            return;
        }
        self.autoEnabled = YES;
        [self updateIdleStatus];
        [self tick];
    } else {
        self.autoEnabled = NO;
        [self stopWatcher];
        [self updateIdleStatus];
    }
}

#pragma mark - Serato automation

#if 0
- (NSRunningApplication *)seratoRunningApplication {
    NSArray<NSRunningApplication *> *apps =
        [NSRunningApplication runningApplicationsWithBundleIdentifier:kSeratoBundleID];
    for (NSRunningApplication *app in apps) {
        if (!app.isTerminated) {
            return app;
        }
    }
    return nil;
}

- (BOOL)isSeratoFrontmost {
    NSRunningApplication *front = [NSWorkspace sharedWorkspace].frontmostApplication;
    return [front.bundleIdentifier isEqualToString:kSeratoBundleID];
}

- (BOOL)seratoWindowBounds:(CGRect *)outBounds {
    NSRunningApplication *app = [self seratoRunningApplication];
    if (!app) {
        return NO;
    }
    AXUIElementRef appElement = AXUIElementCreateApplication(app.processIdentifier);
    if (!appElement) {
        return NO;
    }
    CFTypeRef windowsRef = NULL;
    AXError error = AXUIElementCopyAttributeValue(appElement, kAXWindowsAttribute, &windowsRef);
    CFRelease(appElement);
    if (error != kAXErrorSuccess || !windowsRef) {
        return NO;
    }
    NSArray *windows = CFBridgingRelease(windowsRef);
    CGFloat bestArea = 0;
    CGRect best = CGRectZero;
    for (id item in windows) {
        AXUIElementRef window = (__bridge AXUIElementRef)item;
        CGPoint position = CGPointZero;
        CGSize size = CGSizeZero;
        if (!AXCopyPoint(window, kAXPositionAttribute, &position)
            || !AXCopySize(window, kAXSizeAttribute, &size)) {
            continue;
        }
        CGRect bounds = CGRectMake(position.x, position.y, size.width, size.height);
        CGFloat area = bounds.size.width * bounds.size.height;
        if (area > bestArea) {
            bestArea = area;
            best = bounds;
        }
    }
    if (bestArea <= 0) {
        return NO;
    }
    if (outBounds) {
        *outBounds = best;
    }
    return YES;
}

- (void)activateSerato {
    NSRunningApplication *app = [self seratoRunningApplication];
    [app activateWithOptions:NSApplicationActivateIgnoringOtherApps | NSApplicationActivateAllWindows];
}

- (void)launchSerato {
    NSURL *url = [NSURL fileURLWithPath:ConfiguredSeratoAppPath()];
    NSWorkspaceOpenConfiguration *configuration = [NSWorkspaceOpenConfiguration configuration];
    configuration.activates = YES;
    [[NSWorkspace sharedWorkspace] openApplicationAtURL:url
                                          configuration:configuration
                                      completionHandler:^(NSRunningApplication *app, NSError *error) {
        if (error) {
            dispatch_async(dispatch_get_main_queue(), ^{
                [self failAutopilot:[NSString stringWithFormat:@"无法打开 Serato：%@", error.localizedDescription ?: @""]];
            });
        }
    }];
}

- (void)terminateSerato {
    NSRunningApplication *app = [self seratoRunningApplication];
    if (app) {
        [app terminate];
    }
}

- (void)failAutopilot:(NSString *)message {
    self.lastAutomationError = message ?: @"自动整理失败";
    self.retryAfter = Uptime() + 20.0;
    self.autopilotState = V2AutopilotIdle;
    self.criticalWriteInFlight = NO;
    self.autoSwitch.enabled = self.autoEnabled && !self.usbExportInFlight;
    [self updateIdleStatus];
}

- (void)advanceAutopilotWithStatus:(NSDictionary *)status {
    NSTimeInterval now = Uptime();
    BOOL seratoRunning = [status[@"serato_running"] boolValue];
    NSInteger pendingSync = [status[@"pending_sync"] integerValue];
    NSInteger pendingAnalysis = [status[@"pending_analysis"] integerValue];
    NSInteger unanalyzed = [status[@"unanalyzed"] integerValue];

    switch (self.autopilotState) {
        case V2AutopilotIdle: {
            BOOL work = pendingSync > 0 || pendingAnalysis > 0;
            if (!work) {
                self.pendingObservedAt = 0;
                [self updateIdleStatus];
                return;
            }
            if (self.retryAfter > now) {
                [self updateIdleStatus];
                return;
            }
            if (self.pendingObservedAt == 0) {
                self.pendingObservedAt = now;
            }
            if (seratoRunning) {
                if ([self isSeratoFrontmost]) {
                    [self setPhaseTitle:@"Serato 正在前台使用"
                                 detail:@"切换到后台后会自动继续整理"
                                  color:[NSColor systemOrangeColor]
                                   busy:NO];
                    return;
                }
                if (now - self.pendingObservedAt < 5.0) {
                    [self setPhaseTitle:@"检测到新歌"
                                 detail:@"准备同步到 Serato"
                                  color:[NSColor systemBlueColor]
                                   busy:NO];
                    return;
                }
                self.autopilotState = V2AutopilotQuitForStage;
                self.stateSince = now;
                [self setPhaseTitle:@"正在同步新歌到 Serato"
                             detail:@"正在关闭当前 Serato 会话"
                              color:[NSColor systemBlueColor]
                               busy:YES];
                [self terminateSerato];
                return;
            }
            if (pendingAnalysis > 0 || pendingSync > 0) {
                [self beginStage];
            } else {
                [self beginFinish];
            }
            return;
        }

        case V2AutopilotQuitForStage: {
            if (!seratoRunning) {
                [self beginStage];
            } else if (now - self.stateSince > 30.0) {
                [self failAutopilot:@"Serato 未能自动退出，请手动退出后重试"];
            }
            return;
        }

        case V2AutopilotStageRunning:
        case V2AutopilotFinishRunning:
            return;

        case V2AutopilotWaitLaunchForAnalysis: {
            if (seratoRunning) {
                self.autopilotState = V2AutopilotWaitSeratoWindowForAnalysis;
                self.stateSince = now;
                [self setPhaseTitle:@"Serato 正在加载曲库"
                             detail:@"准备进入“新歌存放”"
                              color:[NSColor systemBlueColor]
                               busy:YES];
            } else if (now - self.stateSince > 30.0) {
                [self failAutopilot:@"Serato 未能启动"];
            }
            return;
        }

        case V2AutopilotWaitSeratoWindowForAnalysis: {
            if (!seratoRunning) {
                [self failAutopilot:@"Serato 在加载过程中退出"];
                return;
            }
            if (now - self.stateSince < 8.0) {
                return;
            }
            CGRect bounds = CGRectZero;
            if (![self seratoWindowBounds:&bounds]) {
                if (now - self.stateSince > 25.0) {
                    [self failAutopilot:@"无法读取 Serato 窗口位置，请确认已开启辅助功能权限"];
                }
                return;
            }
            self.autopilotState = V2AutopilotClickAnalysisSequence;
            self.stateSince = now;
            [self setPhaseTitle:@"正在打开“新歌存放”"
                         detail:@"准备点击 Serato 的“分析文件”"
                          color:[NSColor systemBlueColor]
                           busy:YES];
            [self runAnalysisClickSequenceWithBounds:bounds];
            return;
        }

        case V2AutopilotClickAnalysisSequence:
            return;

        case V2AutopilotWaitAnalysis: {
            if (now - self.analysisClickedAt < 3.0) {
                return;
            }
            if (unanalyzed == 0) {
                if (self.analysisStableSince == 0) {
                    self.analysisStableSince = now;
                }
                if (now - self.analysisStableSince >= 2.5) {
                    self.analysisTimedOut = NO;
                    [self beginQuitForFinish];
                }
            } else {
                self.analysisStableSince = 0;
                [self setPhaseTitle:@"Serato 正在分析 BPM"
                             detail:[NSString stringWithFormat:@"剩余 %@ 首", IntegerText(unanalyzed)]
                              color:[NSColor systemBlueColor]
                               busy:YES];
                if (now > self.analysisDeadline) {
                    self.analysisTimedOut = YES;
                    [self beginQuitForFinish];
                }
            }
            return;
        }

        case V2AutopilotQuitForFinish: {
            if (!seratoRunning) {
                [self beginFinish];
            } else if (now - self.stateSince > 30.0) {
                [self failAutopilot:@"Serato 未能保存分析结果"];
            }
            return;
        }

        case V2AutopilotWaitLaunchForRelaunch: {
            if (seratoRunning) {
                self.autopilotState = V2AutopilotWaitSeratoWindowForRelaunch;
                self.stateSince = now;
                self.relaunchReadyAt = now + 8.0;
            } else if (now - self.stateSince > 15.0) {
                [self failAutopilot:@"整理已完成，但 Serato 未能重新打开"];
            }
            return;
        }

        case V2AutopilotWaitSeratoWindowForRelaunch: {
            if (!seratoRunning) {
                [self failAutopilot:@"Serato 重新打开后退出"];
                return;
            }
            if (now < self.relaunchReadyAt) {
                return;
            }
            CGRect bounds = CGRectZero;
            if (![self seratoWindowBounds:&bounds]) {
                if (now - self.stateSince > 35.0) {
                    [self failAutopilot:@"整理已完成，但无法定位 Serato 窗口"];
                }
                return;
            }
            [self activateSerato];
            CGPoint cratePoint = CGPointMake(
                bounds.origin.x + bounds.size.width * 0.052,
                bounds.origin.y + bounds.size.height * 0.649);
            PostMouseClick(cratePoint);

            self.autopilotState = V2AutopilotIdle;
            self.pendingObservedAt = 0;
            self.retryAfter = 0;
            self.lastAutomationError = @"";
            self.completionMessageUntil = Uptime() + 18.0;
            self.lastCompletionDetail = self.lastCompletionDetail.length > 0
                ? self.lastCompletionDetail
                : @"BPM 修正与 BeatGrid 校准已完成";
            self.autoSwitch.enabled = YES;
            [self updateIdleStatus];
            [self refreshStorageReport];
            return;
        }
    }
}

- (void)beginStage {
    self.autopilotState = V2AutopilotStageRunning;
    self.criticalWriteInFlight = YES;
    self.autoSwitch.enabled = NO;
    self.stateSince = Uptime();
    [self setPhaseTitle:@"正在写入 Serato 曲库"
                 detail:@"同步新歌并建立待分析列表"
                  color:[NSColor systemBlueColor]
                   busy:YES];

    __weak AppDelegate *weakSelf = self;
    dispatch_async(self.workerQueue, ^{
        AppDelegate *strongSelf = weakSelf;
        if (!strongSelf) return;
        NSString *output = nil;
        NSString *error = nil;
        NSInteger code = [strongSelf runPythonScript:ProjectPath(@"serato_pipeline.py")
                                           arguments:@[@"--stage"]
                                              output:&output
                                               error:&error];
        NSDictionary *payload = code == 0 ? [strongSelf dictionaryFromOutput:output] : nil;
        dispatch_async(dispatch_get_main_queue(), ^{
            AppDelegate *mainSelf = weakSelf;
            if (!mainSelf) return;
            mainSelf.criticalWriteInFlight = NO;
            mainSelf.autoSwitch.enabled = mainSelf.autoEnabled && !mainSelf.usbExportInFlight;
            if (!mainSelf.autoEnabled) {
                mainSelf.autopilotState = V2AutopilotIdle;
                [mainSelf updateIdleStatus];
                return;
            }
            if (!payload || ![payload[@"ok"] boolValue]) {
                NSString *reason = payload[@"reason"];
                if ([reason isEqualToString:@"serato_running"]) {
                    mainSelf.autopilotState = V2AutopilotIdle;
                    mainSelf.retryAfter = Uptime() + 4.0;
                    mainSelf.lastAutomationError = @"Serato 仍在运行，稍后继续";
                    [mainSelf updateIdleStatus];
                } else {
                    [mainSelf failAutopilot:(payload[@"error"] ?: @"无法写入 Serato 曲库")];
                }
                return;
            }
            NSInteger staged = [payload[@"staged_count_now"] integerValue];
            mainSelf.stagedCount = staged;
            NSInteger pendingAnalysis = [payload[@"pending_analysis"] integerValue];
            if (staged > 0) {
                mainSelf.autopilotState = V2AutopilotWaitLaunchForAnalysis;
                mainSelf.stateSince = Uptime();
                [mainSelf setPhaseTitle:@"正在打开 Serato"
                                 detail:[NSString stringWithFormat:@"准备分析 %@ 首新歌", IntegerText(staged)]
                                  color:[NSColor systemBlueColor]
                                   busy:YES];
                [mainSelf launchSerato];
            } else if (pendingAnalysis == 0) {
                [mainSelf beginFinish];
            } else {
                [mainSelf failAutopilot:@"没有找到可分析的新歌"];
            }
        });
    });
}

- (void)beginQuitForFinish {
    if ([[self seratoRunningApplication] isTerminated] || ![self seratoRunningApplication]) {
        [self beginFinish];
        return;
    }
    self.autopilotState = V2AutopilotQuitForFinish;
    self.stateSince = Uptime();
    [self setPhaseTitle:@"正在保存分析结果"
                 detail:@"准备修正 BPM 并校准 BeatGrid"
                  color:[NSColor systemBlueColor]
                   busy:YES];
    [self terminateSerato];
}

- (NSInteger)countAfterPrefix:(NSString *)prefix inResult:(NSString *)result {
    if (![result isKindOfClass:[NSString class]] || ![result hasPrefix:prefix]) {
        return 0;
    }
    NSString *remainder = [result substringFromIndex:prefix.length];
    NSRange underscore = [remainder rangeOfString:@"_"];
    if (underscore.location != NSNotFound) {
        remainder = [remainder substringToIndex:underscore.location];
    }
    return remainder.integerValue;
}

- (void)beginFinish {
    self.autopilotState = V2AutopilotFinishRunning;
    self.criticalWriteInFlight = YES;
    self.autoSwitch.enabled = NO;
    self.stateSince = Uptime();
    [self setPhaseTitle:@"正在校准 BPM 和 BeatGrid"
                 detail:@"先调整低 BPM，再对齐低频鼓点网格"
                  color:[NSColor systemBlueColor]
                   busy:YES];

    __weak AppDelegate *weakSelf = self;
    dispatch_async(self.workerQueue, ^{
        AppDelegate *strongSelf = weakSelf;
        if (!strongSelf) return;
        NSString *output = nil;
        NSString *error = nil;
        NSInteger code = [strongSelf runPythonScript:ProjectPath(@"serato_pipeline.py")
                                           arguments:@[@"--finish"]
                                              output:&output
                                               error:&error];
        NSDictionary *payload = code == 0 ? [strongSelf dictionaryFromOutput:output] : nil;
        dispatch_async(dispatch_get_main_queue(), ^{
            AppDelegate *mainSelf = weakSelf;
            if (!mainSelf) return;
            mainSelf.criticalWriteInFlight = NO;
            mainSelf.autoSwitch.enabled = mainSelf.autoEnabled && !mainSelf.usbExportInFlight;
            if (!payload || ![payload[@"ok"] boolValue]) {
                [mainSelf failAutopilot:(payload[@"error"] ?: @"BPM 或网格校准失败")];
                return;
            }
            NSString *bpmResult = [payload[@"bpm_result"] isKindOfClass:[NSString class]] ? payload[@"bpm_result"] : @"";
            NSDictionary *gridResult = [payload[@"beatgrid_result"] isKindOfClass:[NSDictionary class]] ? payload[@"beatgrid_result"] : @{};
            mainSelf.lastFixedCount = [mainSelf countAfterPrefix:@"bpm_fixed_" inResult:bpmResult];
            NSInteger gridFixedCount = [gridResult[@"written"] respondsToSelector:@selector(integerValue)]
                ? [gridResult[@"written"] integerValue]
                : 0;

            if (mainSelf.analysisTimedOut) {
                mainSelf.lastCompletionDetail = @"部分歌曲未识别 BPM，其他新歌已完成整理";
            } else {
                mainSelf.lastCompletionDetail = [NSString stringWithFormat:@"已修正 %@ 首 BPM · 校准 %@ 首网格",
                                                  IntegerText(mainSelf.lastFixedCount),
                                                  IntegerText(gridFixedCount)];
            }

            if (!mainSelf.autoEnabled) {
                [mainSelf updateIdleStatus];
                return;
            }
            mainSelf.autopilotState = V2AutopilotWaitLaunchForRelaunch;
            mainSelf.stateSince = Uptime();
            [mainSelf setPhaseTitle:@"正在返回 Serato"
                             detail:@"打开“新歌存放”查看整理结果"
                              color:[NSColor systemBlueColor]
                               busy:YES];
            [mainSelf launchSerato];
        });
    });
}

- (void)runAnalysisClickSequenceWithBounds:(CGRect)bounds {
    __weak AppDelegate *weakSelf = self;
    [self activateSerato];
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(0.7 * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
        AppDelegate *strongSelf = weakSelf;
        if (!strongSelf || !strongSelf.autoEnabled || strongSelf.autopilotState != V2AutopilotClickAnalysisSequence) return;
        CGPoint newCrate = CGPointMake(
            bounds.origin.x + bounds.size.width * 0.052,
            bounds.origin.y + bounds.size.height * 0.649);
        PostMouseClick(newCrate);

        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(1.15 * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
            AppDelegate *stepSelf = weakSelf;
            if (!stepSelf || !stepSelf.autoEnabled || stepSelf.autopilotState != V2AutopilotClickAnalysisSequence) return;
            CGPoint firstTrack = CGPointMake(
                bounds.origin.x + bounds.size.width * 0.45,
                bounds.origin.y + bounds.size.height * 0.615);
            PostMouseClick(firstTrack);

            dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(0.45 * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
                AppDelegate *selectSelf = weakSelf;
                if (!selectSelf || !selectSelf.autoEnabled || selectSelf.autopilotState != V2AutopilotClickAnalysisSequence) return;
                PostCommandA();

                dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(0.4 * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
                    AppDelegate *clickSelf = weakSelf;
                    if (!clickSelf || !clickSelf.autoEnabled || clickSelf.autopilotState != V2AutopilotClickAnalysisSequence) return;
                    CGPoint analyzeButton = CGPointMake(
                        bounds.origin.x + bounds.size.width * 0.222,
                        bounds.origin.y + bounds.size.height * 0.543);
                    PostMouseClick(analyzeButton);

                    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(2.0 * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
                        AppDelegate *doneSelf = weakSelf;
                        if (!doneSelf || !doneSelf.autoEnabled || doneSelf.autopilotState != V2AutopilotClickAnalysisSequence) return;
                        doneSelf.autopilotState = V2AutopilotWaitAnalysis;
                        doneSelf.analysisClickedAt = Uptime();
                        doneSelf.analysisStableSince = 0;
                        doneSelf.analysisDeadline = doneSelf.analysisClickedAt
                            + MAX(180.0, (double)MAX(doneSelf.stagedCount, 1) * 12.0);
                        [doneSelf setPhaseTitle:@"Serato 正在分析 BPM"
                                         detail:@"等待新歌完成分析"
                                          color:[NSColor systemBlueColor]
                                           busy:YES];
                    });
                });
            });
        });
    });
}

#endif

#pragma mark - UI automation pipeline

- (NSDictionary *)runPipelineAction:(NSString *)action
                         extraArgs:(NSArray<NSString *> *)extraArgs
                            error:(NSString **)error {
    NSArray<NSString *> *arguments = @[action];
    if (extraArgs.count > 0) {
        arguments = [arguments arrayByAddingObjectsFromArray:extraArgs];
    }
    NSString *output = nil;
    NSString *stderrText = nil;
    NSInteger code = [self runPythonScript:ProjectPath(@"serato_pipeline.py")
                                 arguments:arguments
                                    output:&output
                                     error:&stderrText];
    NSDictionary *payload = [self dictionaryFromOutput:output];
    if (code != 0 || !payload) {
        if (error) {
            *error = payload[@"error"] ?: stderrText ?: @"自动流程命令执行失败";
        }
        return nil;
    }
    return payload;
}

- (void)setBatchStatusTitle:(NSString *)title
                     detail:(NSString *)detail
                      color:(NSColor *)color
                       busy:(BOOL)busy {
    dispatch_async(dispatch_get_main_queue(), ^{
        if (!self.autoEnabled || !self.uiBatchRunning) {
            return;
        }
        [self setPhaseTitle:title detail:detail color:color busy:busy];
    });
}

- (void)failUIBatchWithMessage:(NSString *)message retryDelay:(NSTimeInterval)delay {
    dispatch_async(dispatch_get_main_queue(), ^{
        self.lastAutomationError = message ?: @"自动整理失败";
        self.retryAfter = Uptime() + MAX(delay, 5.0);
        [self updateIdleStatus];
    });
}

- (BOOL)waitForPipelineSnapshot:(NSDictionary **)snapshotOut
                          test:(BOOL (^)(NSDictionary *snapshot))test
                       timeout:(NSTimeInterval)timeout
                     progress:(void (^)(NSDictionary *snapshot))progress
                         error:(NSString **)error {
    NSTimeInterval started = Uptime();
    NSDictionary *latest = nil;
    while (Uptime() - started < timeout) {
        if (!self.autoEnabled) {
            if (error) *error = @"已关闭自动整理";
            return NO;
        }
        NSDictionary *snapshot = [self runPipelineAction:@"--ui-status"
                                               extraArgs:@[]
                                                   error:error];
        if (!snapshot) {
            return NO;
        }
        latest = snapshot;
        if (progress) {
            progress(snapshot);
        }
        if (!test || test(snapshot)) {
            if (snapshotOut) *snapshotOut = snapshot;
            return YES;
        }
        usleep(700000);
    }
    if (snapshotOut) *snapshotOut = latest;
    if (error) *error = @"等待 Serato 完成操作超时";
    return NO;
}

- (void)startUIBatchWithStatus:(NSDictionary *)status {
    if (self.uiBatchRunning || !self.autoEnabled) {
        return;
    }
    if (![self automationPermissionsReady]) {
        [self promptForPermissionsIfNeeded];
        return;
    }
    self.uiBatchRunning = YES;
    self.autoSwitch.enabled = NO;
    self.usbButton.enabled = NO;
    self.deleteSourceButton.enabled = NO;
    __weak AppDelegate *weakSelf = self;
    dispatch_async(self.uiAutomationQueue, ^{
        AppDelegate *strongSelf = weakSelf;
        if (!strongSelf) return;
        NSString *failure = nil;
        [strongSelf runUIBatchFromSnapshot:status error:&failure];
        dispatch_async(dispatch_get_main_queue(), ^{
            AppDelegate *mainSelf = weakSelf;
            if (!mainSelf) return;
            mainSelf.uiBatchRunning = NO;
            mainSelf.autoSwitch.enabled = mainSelf.autoEnabled && !mainSelf.usbExportInFlight;
            mainSelf.usbButton.enabled = !mainSelf.usbExportInFlight;
            NSDictionary *netease = mainSelf.storageReport[@"netease"];
            mainSelf.deleteSourceButton.enabled =
                [netease[@"source_count"] longLongValue] > 0 && !mainSelf.usbExportInFlight;
            if (!mainSelf.autoEnabled) {
                [mainSelf updateIdleStatus];
                return;
            }
            if (failure.length > 0) {
                mainSelf.lastAutomationError = failure;
                mainSelf.retryAfter = Uptime() + 25.0;
                [mainSelf updateIdleStatus];
            } else {
                [mainSelf updateIdleStatus];
                [mainSelf refreshStorageReport];
            }
        });
    });
}

- (BOOL)runUIBatchFromSnapshot:(NSDictionary *)initialSnapshot
                          error:(NSString **)error {
    NSDictionary *snapshot = initialSnapshot;
    NSInteger batchCount = [snapshot[@"item_count"] integerValue];
    if (batchCount <= 0) {
        return YES;
    }

    [SeratoUIAutomation dismissSeratoMenus];
    [self setBatchStatusTitle:@"正在连接 Serato"
                       detail:@"保持当前会话不退出，准备自动导入"
                        color:[NSColor systemBlueColor]
                         busy:YES];
    NSString *seratoError = nil;
    if (![SeratoUIAutomation ensureSeratoReadyWithTimeout:35.0 error:&seratoError]) {
        if (error) *error = seratoError ?: @"Serato 尚未准备好";
        return NO;
    }

    snapshot = [self runPipelineAction:@"--ui-status" extraArgs:@[] error:error];
    if (!snapshot) {
        return NO;
    }
    if ([snapshot[@"item_count"] integerValue] <= 0) {
        return YES;
    }

    // 1. Import every pending file into the "新歌存放" crate without closing Serato.
    NSArray<NSDictionary *> *items = snapshot[@"items"];
    NSMutableArray<NSString *> *importPaths = [NSMutableArray array];
    for (NSDictionary *item in items) {
        if (![item[@"in_new_crate"] boolValue] && [item[@"file_path"] isKindOfClass:[NSString class]]) {
            [importPaths addObject:item[@"file_path"]];
        }
    }
    if (importPaths.count > 0) {
        [self setBatchStatusTitle:@"正在导入新歌到 Serato"
                           detail:[NSString stringWithFormat:@"%@ 首新歌，不关闭当前 Serato", IntegerText((long long)importPaths.count)]
                            color:[NSColor systemBlueColor]
                             busy:YES];
        NSString *dragError = nil;
        if (![SeratoUIAutomation dragFiles:importPaths
                               toCrateName:ConfiguredCrateName()
                                parentName:nil
                            parentExpanded:YES
                                     error:&dragError]) {
            if (error) *error = dragError ?: @"无法把新歌拖入 Serato";
            return NO;
        }
        NSDictionary *update = nil;
        BOOL imported = [self waitForPipelineSnapshot:&update
                                                test:^BOOL(NSDictionary *value) {
            return [value[@"import_needed_count"] integerValue] == 0;
        }
                                             timeout:18.0
                                            progress:nil
                                               error:&dragError];
        if (!imported && self.autoEnabled) {
            // One retry helps when Serato is still finishing its startup scan.
            if ([SeratoUIAutomation dragFiles:importPaths
                                  toCrateName:ConfiguredCrateName()
                                   parentName:nil
                               parentExpanded:YES
                                        error:&dragError]) {
                imported = [self waitForPipelineSnapshot:&update
                                                     test:^BOOL(NSDictionary *value) {
                    return [value[@"import_needed_count"] integerValue] == 0;
                }
                                                  timeout:18.0
                                                 progress:nil
                                                    error:&dragError];
            }
        }
        if (!imported) {
            if (error) *error = dragError ?: @"等待 Serato 导入新歌超时";
            return NO;
        }
        snapshot = update;
    }

    if (!self.autoEnabled) {
        if (error) *error = @"已关闭自动整理";
        return NO;
    }

    // 2. Select the new-song crate and click Analyze Files.
    if ([snapshot[@"analysis_needed_count"] integerValue] > 0) {
        [self setBatchStatusTitle:@"正在分析 BPM"
                           detail:[NSString stringWithFormat:@"进入“%@”并点击“分析文件”",
                                   ConfiguredCrateName()]
                            color:[NSColor systemBlueColor]
                             busy:YES];
        NSString *uiError = nil;
        [SeratoUIAutomation selectCrateNamed:ConfiguredCrateName()
                                  parentName:nil
                              parentExpanded:YES
                                       error:nil];
        usleep(300000);
        BOOL clicked = [SeratoUIAutomation clickAnalyzeFilesWithError:&uiError];
        if (!clicked) {
            usleep(500000);
            clicked = [SeratoUIAutomation clickAnalyzeFilesWithError:&uiError];
        }
        if (!clicked) {
            if (error) *error = uiError ?: @"无法点击 Serato 的“分析文件”";
            return NO;
        }

        NSDictionary *afterAnalysis = nil;
        NSTimeInterval analysisTimeout = MAX(180.0, (double)batchCount * 12.0);
        BOOL analyzed = [self waitForPipelineSnapshot:&afterAnalysis
                                                 test:^BOOL(NSDictionary *value) {
            return [value[@"analysis_needed_count"] integerValue] == 0;
        }
                                              timeout:analysisTimeout
                                             progress:^(NSDictionary *value) {
            NSInteger remaining = [value[@"analysis_needed_count"] integerValue];
            if (remaining > 0) {
                [self setBatchStatusTitle:@"Serato 正在分析 BPM"
                                   detail:[NSString stringWithFormat:@"剩余 %@ 首", IntegerText((long long)remaining)]
                                    color:[NSColor systemBlueColor]
                                     busy:YES];
            }
        }
                                                 error:&uiError];
        if (!analyzed) {
            if (error) *error = uiError ?: @"等待 Serato 分析 BPM 超时";
            return NO;
        }
        snapshot = afterAnalysis;
    }

    if (!self.autoEnabled) {
        if (error) *error = @"已关闭自动整理";
        return NO;
    }

    // 3. Update BPM tags for low/half BPM tracks, then ask Serato to re-scan
    // the tags from the Files panel. Serato writes its own SQLite database.
    if ([snapshot[@"bpm_fix_needed_count"] integerValue] > 0) {
        [self setBatchStatusTitle:@"正在修正低 BPM"
                           detail:@"写入 BPM 标签并让 Serato 重新扫描"
                            color:[NSColor systemBlueColor]
                             busy:YES];
        NSString *fixError = nil;
        NSDictionary *prepare = [self runPipelineAction:@"--ui-prepare-bpm-tags"
                                              extraArgs:@[]
                                                  error:&fixError];
        if (!prepare || ![prepare[@"ok"] boolValue]) {
            if (error) *error = fixError ?: @"无法写入 BPM 标签";
            return NO;
        }
        BOOL rescanNeeded = [prepare[@"rescan_needed"] boolValue];
        if (rescanNeeded) {
            BOOL rescanned = [SeratoUIAutomation triggerRescanFileInfoWithError:&fixError];
            if (!rescanned) {
                if (error) *error = fixError ?: @"无法触发 Serato 重新扫描文件信息";
                return NO;
            }
            NSDictionary *afterFix = nil;
            BOOL fixed = [self waitForPipelineSnapshot:&afterFix
                                                  test:^BOOL(NSDictionary *value) {
                return [value[@"bpm_fix_needed_count"] integerValue] == 0;
            }
                                               timeout:60.0
                                              progress:^(NSDictionary *value) {
                NSInteger remaining = [value[@"bpm_fix_needed_count"] integerValue];
                if (remaining > 0) {
                    [self setBatchStatusTitle:@"等待 Serato 重新扫描 BPM"
                                       detail:[NSString stringWithFormat:@"剩余 %@ 首", IntegerText((long long)remaining)]
                                        color:[NSColor systemBlueColor]
                                         busy:YES];
                }
            }
                                                  error:&fixError];
            if (!fixed) {
                // A second pass catches tracks that Serato had not flushed yet.
                usleep(1200000);
                [SeratoUIAutomation triggerRescanFileInfoWithError:nil];
                fixed = [self waitForPipelineSnapshot:&afterFix
                                                 test:^BOOL(NSDictionary *value) {
                    return [value[@"bpm_fix_needed_count"] integerValue] == 0;
                }
                                              timeout:45.0
                                             progress:nil
                                                error:&fixError];
            }
            if (!fixed) {
                if (error) *error = fixError ?: @"等待 Serato 更新 BPM 超时";
                return NO;
            }
            snapshot = afterFix;
        }
    }

    if (!self.autoEnabled) {
        if (error) *error = @"已关闭自动整理";
        return NO;
    }

    snapshot = [self runPipelineAction:@"--ui-status" extraArgs:@[] error:error];
    if (!snapshot) {
        return NO;
    }
    if ([snapshot[@"item_count"] integerValue] > 0
        && ![snapshot[@"complete"] boolValue]) {
        if (error) *error = @"仍有歌曲尚未完成整理，稍后自动重试";
        return NO;
    }

    // 4. Acknowledge only our local JSON queue; Serato has already saved its own DB.
    NSString *ackPath = ProjectPath(@"state/ui_ack.json");
    NSDictionary *ackPayload = @{
        @"items": snapshot[@"items"] ?: @[],
        @"unresolved": snapshot[@"unresolved"] ?: @[],
    };
    [self writeJSON:ackPath value:ackPayload];
    NSString *ackError = nil;
    NSDictionary *ackResult = [self runPipelineAction:@"--ui-ack"
                                            extraArgs:@[ackPath]
                                                error:&ackError];
    if (!ackResult) {
        if (error) *error = ackError ?: @"无法保存自动整理状态";
        return NO;
    }
    NSDictionary *latestSnapshot = ackResult[@"snapshot"];
    if ([latestSnapshot isKindOfClass:[NSDictionary class]]) {
        dispatch_async(dispatch_get_main_queue(), ^{
            self.pipelineStatus = latestSnapshot;
        });
    }

    // Leave the user in the expected Serato view.
    [SeratoUIAutomation ensureAllLibraryViewWithError:nil];
    [SeratoUIAutomation selectCrateNamed:ConfiguredCrateName()
                              parentName:nil
                          parentExpanded:YES
                                   error:nil];

    NSInteger unresolvedCount = [snapshot[@"unresolved"] count];
    NSString *detail = [NSString stringWithFormat:
        @"已导入 %@ 首新歌 · 已完成 BPM 分析",
        IntegerText((long long)batchCount)];
    if (unresolvedCount > 0) {
        detail = [detail stringByAppendingFormat:@" · %@ 首未识别 BPM",
                  IntegerText((long long)unresolvedCount)];
    }
    dispatch_async(dispatch_get_main_queue(), ^{
        self.lastCompletionDetail = detail;
        self.completionMessageUntil = Uptime() + 20.0;
        self.retryAfter = 0;
        self.lastAutomationError = @"";
        if (self.autoEnabled) {
            [self updateIdleStatus];
        }
    });
    return YES;
}

#pragma mark - NetEase source deletion

- (void)deleteNeteaseSources:(id)sender {
    NSDictionary *netease = self.storageReport[@"netease"];
    long long count = [netease[@"source_count"] longLongValue];
    long long bytes = [netease[@"source_bytes"] longLongValue];
    if (count <= 0) {
        [self showAlert:@"没有可删除的转换前文件" informative:@""];
        return;
    }

    NSAlert *alert = [[NSAlert alloc] init];
    alert.alertStyle = NSAlertStyleWarning;
    alert.messageText = @"确定删除转换前歌曲文件？";
    alert.informativeText = [NSString stringWithFormat:
        @"将删除 %@ 个源文件，释放约 %@。\n\n"
        @"只清理网易云音乐目录内的 NCM、歌词和已处理文件；"
        @"不会删除 Serato 曲库、转换后的歌曲或 U 盘文件。",
        IntegerText(count), FormatBytes(bytes)];
    [alert addButtonWithTitle:@"删除"];
    [alert addButtonWithTitle:@"取消"];
    if ([alert runModal] != NSAlertFirstButtonReturn) {
        return;
    }

    self.deleteSourceButton.enabled = NO;
    __weak AppDelegate *weakSelf = self;
    dispatch_async(self.workerQueue, ^{
        AppDelegate *strongSelf = weakSelf;
        if (!strongSelf) return;
        NSString *output = nil;
        NSString *error = nil;
        NSInteger code = [strongSelf runPythonScript:ProjectPath(@"storage_report.py")
                                           arguments:@[@"--delete-sources"]
                                              output:&output
                                               error:&error];
        NSDictionary *payload = code == 0 ? [strongSelf dictionaryFromOutput:output] : nil;
        dispatch_async(dispatch_get_main_queue(), ^{
            AppDelegate *mainSelf = weakSelf;
            if (!mainSelf) return;
            if (!payload || ![payload[@"ok"] boolValue]) {
                [mainSelf showAlert:@"删除未完成" informative:payload[@"error"] ?: error ?: @"未知错误"];
                [mainSelf refreshStorageReport];
                return;
            }
            mainSelf.storageReport = [payload mutableCopy];
            [mainSelf applyStorageReport:payload];
            NSString *message = [NSString stringWithFormat:@"已删除 %@ 个转换前文件",
                                 IntegerText([payload[@"deleted_count"] longLongValue])];
            NSString *detail = [NSString stringWithFormat:@"已释放 %@%@",
                                FormatBytes([payload[@"freed_bytes"] longLongValue]),
                                [payload[@"failed_count"] integerValue] > 0
                                    ? [NSString stringWithFormat:@"，%@ 个文件未能删除",
                                       IntegerText([payload[@"failed_count"] longLongValue])]
                                    : @""];
            [mainSelf showAlert:message informative:detail];
        });
    });
}

#pragma mark - P0/P1 panels

- (void)refreshTaskCenter {
    self.lastTaskCenterRefresh = Uptime();
    NSDictionary *payload = [self readJSON:ProjectPath(@"state/task_center.json")];
    self.taskCenterPayload = [payload isKindOfClass:[NSDictionary class]] ? payload : @{};
    NSArray *tasks = [self.taskCenterPayload[@"tasks"] isKindOfClass:[NSArray class]]
        ? self.taskCenterPayload[@"tasks"] : @[];
    NSDictionary *energyTask = nil;
    for (NSDictionary *task in tasks) {
        if ([task isKindOfClass:[NSDictionary class]]
            && [task[@"id"] isEqualToString:@"energy_backfill"]) {
            energyTask = task;
            break;
        }
    }
    BOOL paused = [self.taskCenterPayload[@"energy_paused"] boolValue]
        || [energyTask[@"paused"] boolValue];
    self.energyPauseButton.enabled = energyTask != nil;
    NSString *symbol = paused ? @"play.circle" : @"pause.circle";
    NSImage *image = [NSImage imageWithSystemSymbolName:symbol
                               accessibilityDescription:paused ? @"继续分析" : @"暂停分析"];
    self.energyPauseButton.image = [image imageWithSymbolConfiguration:
        [NSImageSymbolConfiguration configurationWithPointSize:12
                                                       weight:NSFontWeightSemibold]];
    self.energyPauseButton.toolTip = paused ? @"继续 Essentia 分析" : @"暂停 Essentia 分析";
    if (tasks.count == 0) {
        self.taskSummaryLabel.stringValue = @"后台任务空闲";
        self.taskDetailLabel.stringValue = @"";
        return;
    }
    NSInteger busyCount = [self.taskCenterPayload[@"busy_count"] integerValue];
    NSDictionary *first = [tasks.firstObject isKindOfClass:[NSDictionary class]]
        ? tasks.firstObject : @{};
    NSString *group = [first[@"group"] isKindOfClass:[NSString class]]
        ? first[@"group"] : @"";
    NSString *detail = [first[@"detail"] isKindOfClass:[NSString class]]
        ? first[@"detail"] : @"";
    NSString *currentFile = [first[@"current_file"] isKindOfClass:[NSString class]]
        ? first[@"current_file"] : @"";
    self.taskSummaryLabel.stringValue = busyCount > 0
        ? [NSString stringWithFormat:@"%@ · %ld 个任务运行中", group, (long)busyCount]
        : [NSString stringWithFormat:@"%@ · 共 %ld 个任务", group, (long)tasks.count];
    NSMutableArray<NSString *> *parts = [NSMutableArray array];
    if (detail.length > 0) [parts addObject:detail];
    if (currentFile.length > 0) [parts addObject:currentFile];
    self.taskDetailLabel.stringValue = [parts componentsJoinedByString:@" · "];
}

- (void)toggleEnergyPause:(id)sender {
    if (self.taskCenterInFlight) return;
    BOOL paused = [self.taskCenterPayload[@"energy_paused"] boolValue];
    NSString *action = paused ? @"resume-energy" : @"pause-energy";
    self.taskCenterInFlight = YES;
    self.energyPauseButton.enabled = NO;
    __weak AppDelegate *weakSelf = self;
    dispatch_async(self.workerQueue, ^{
        AppDelegate *strongSelf = weakSelf;
        if (!strongSelf) return;
        NSString *output = nil;
        NSString *error = nil;
        NSInteger code = [strongSelf runPythonScript:ProjectPath(@"task_center.py")
                                           arguments:@[action]
                                              output:&output
                                               error:&error];
        NSDictionary *payload = [strongSelf dictionaryFromOutput:output];
        dispatch_async(dispatch_get_main_queue(), ^{
            AppDelegate *mainSelf = weakSelf;
            if (!mainSelf) return;
            mainSelf.taskCenterInFlight = NO;
            if (code == 0 && [payload isKindOfClass:[NSDictionary class]]) {
                mainSelf.taskCenterPayload = payload;
                [mainSelf refreshTaskCenter];
                [mainSelf showToast:paused ? @"已继续 Essentia 分析" : @"已暂停 Essentia 分析"];
            } else {
                [mainSelf showToast:@"无法更新任务状态"];
                [mainSelf refreshTaskCenter];
            }
        });
    });
}

- (void)refreshTaskCenterNow:(id)sender {
    if (self.taskCenterInFlight) return;
    self.taskCenterInFlight = YES;
    __weak AppDelegate *weakSelf = self;
    dispatch_async(self.workerQueue, ^{
        AppDelegate *strongSelf = weakSelf;
        if (!strongSelf) return;
        NSString *output = nil;
        NSString *error = nil;
        NSInteger code = [strongSelf runPythonScript:ProjectPath(@"task_center.py")
                                           arguments:@[@"snapshot"]
                                              output:&output
                                               error:&error];
        NSDictionary *payload = [strongSelf dictionaryFromOutput:output];
        dispatch_async(dispatch_get_main_queue(), ^{
            AppDelegate *mainSelf = weakSelf;
            if (!mainSelf) return;
            mainSelf.taskCenterInFlight = NO;
            if (code == 0 && [payload isKindOfClass:[NSDictionary class]]) {
                mainSelf.taskCenterPayload = payload;
                [mainSelf refreshTaskCenter];
            }
        });
    });
}

- (void)refreshCalibrationSummary {
    NSDictionary *payload = [self readJSON:ProjectPath(@"state/energy_calibration.json")];
    NSDictionary *anchors = [payload[@"anchors"] isKindOfClass:[NSDictionary class]]
        ? payload[@"anchors"] : @{};
    NSInteger counts[5] = {0, 0, 0, 0, 0};
    for (id rawValue in anchors.allValues) {
        if (![rawValue isKindOfClass:[NSDictionary class]]) continue;
        NSDictionary *item = rawValue;
        NSString *band = [self calibrationBandForAnchor:item];
        NSInteger level = band.integerValue;
        if (level >= 1 && level <= 5) {
            counts[level - 1]++;
        }
    }
    NSInteger total = counts[0] + counts[1] + counts[2] + counts[3] + counts[4];
    NSInteger missing = 0;
    NSInteger maxCount = 0;
    for (NSInteger index = 0; index < 5; index++) {
        if (counts[index] == 0) missing++;
        if (counts[index] > maxCount) maxCount = counts[index];
    }
    BOOL active = total >= 50 && missing == 0;
    NSArray<NSColor *> *bandColors = CalibrationBandColors();

    if (active) {
        self.calibrationStatusBadge.stringValue = @"已启用";
        self.calibrationStatusBadge.textColor = AppAccentGreen();
        [self.calibrationStatusBadge setFillColor:
            [AppAccentGreen() colorWithAlphaComponent:0.18]];
    } else {
        self.calibrationStatusBadge.stringValue = @"校准中";
        self.calibrationStatusBadge.textColor = AppAccentAmber();
        [self.calibrationStatusBadge setFillColor:
            [AppAccentAmber() colorWithAlphaComponent:0.16]];
    }

    self.calibrationProgressView.progress = active ? 1.0 : total / 50.0;
    if (active) {
        self.calibrationProgressLabel.stringValue = [NSString stringWithFormat:
            @"锚点 %ld 首 · 已启用", (long)total];
        self.calibrationProgressLabel.textColor = AppAccentGreen();
    } else if (total < 50) {
        self.calibrationProgressLabel.stringValue = [NSString stringWithFormat:
            @"锚点 %ld / 50 · 还需 %ld 首", (long)total, (long)(50 - total)];
        self.calibrationProgressLabel.textColor = AppTextSecondary();
    } else {
        self.calibrationProgressLabel.stringValue = [NSString stringWithFormat:
            @"锚点 %ld / 50 · 缺 %ld 档", (long)total, (long)missing];
        self.calibrationProgressLabel.textColor = AppAccentAmber();
    }
    self.calibrationProgressLabel.toolTip = [NSString stringWithFormat:
        @"%@\n启用条件：累计 50 首锚点，且 1–5 档每档至少 1 首。",
        self.calibrationProgressLabel.stringValue];

    NSDictionary *currentAnchor = [self calibrationAnchorForCurrentTrackInAnchors:anchors];
    NSString *markedBand = [self calibrationBandForAnchor:currentAnchor];
    NSInteger markedLevel = markedBand.integerValue;
    BOOL hasTrack = self.currentTrackFilePath.length > 0;

    NSArray<NSString *> *bandDescriptions = @[
        @"1 档（最低能量）",
        @"2 档",
        @"3 档",
        @"4 档",
        @"5 档（最高能量）",
    ];
    NSArray<NSButton *> *bandTiles = @[
        self.calibrationLevel1Button,
        self.calibrationLevel2Button,
        self.calibrationLevel3Button,
        self.calibrationLevel4Button,
        self.calibrationLevel5Button,
    ];
    for (NSInteger index = 0; index < bandTiles.count; index++) {
        EnergyBandTileButton *tile = (EnergyBandTileButton *)bandTiles[index];
        BOOL isCurrent = markedBand.length > 0
            && [markedBand isEqualToString:[NSString stringWithFormat:@"%ld",
                (long)(index + 1)]];
        tile.bandColor = bandColors[index];
        tile.anchorCount = counts[index];
        tile.maxAnchorCount = maxCount;
        tile.currentBand = isCurrent;
        tile.alphaValue = hasTrack ? 1.0 : 0.62;
        tile.toolTip = isCurrent
            ? [NSString stringWithFormat:@"当前歌曲已标为 %@，点击可保持",
                bandDescriptions[index]]
            : [NSString stringWithFormat:@"把当前歌曲标为 %@", bandDescriptions[index]];
    }
    self.calibrationClearButton.enabled = currentAnchor != nil;
    self.calibrationClearButton.contentTintColor = currentAnchor != nil
        ? AppTextSecondary() : AppTextMuted();

    if (hasTrack) {
        NSString *title = self.currentTrackTitle.length > 0
            ? self.currentTrackTitle : @"未知曲目";
        NSString *artist = [(self.currentTrackArtist ?: @"")
            stringByTrimmingCharactersInSet:[NSCharacterSet whitespaceAndNewlineCharacterSet]];
        self.calibrationTargetLabel.stringValue = title;
        self.calibrationTargetLabel.textColor = AppTextPrimary();
        self.calibrationTargetArtistLabel.stringValue = artist.length > 0
            ? [NSString stringWithFormat:@"D%ld · %@", (long)self.selectedDeck, artist]
            : [NSString stringWithFormat:@"D%ld · 未知艺人", (long)self.selectedDeck];
        self.calibrationTargetArtistLabel.textColor = AppTextSecondary();
    } else {
        self.calibrationTargetLabel.stringValue = @"未选择歌曲";
        self.calibrationTargetLabel.textColor = AppTextSecondary();
        self.calibrationTargetArtistLabel.stringValue = @"";
        self.calibrationTargetArtistLabel.textColor = AppTextMuted();
    }
    if (hasTrack && markedLevel >= 1 && markedLevel <= 5) {
        NSColor *bandColor = bandColors[markedLevel - 1];
        self.calibrationBandBadge.stringValue =
            [NSString stringWithFormat:@"%ld 档", (long)markedLevel];
        self.calibrationBandBadge.textColor = bandColor;
        [self.calibrationBandBadge setFillColor:
            [bandColor colorWithAlphaComponent:0.18]];
    } else {
        self.calibrationBandBadge.stringValue = @"未标定";
        self.calibrationBandBadge.textColor = AppTextMuted();
        [self.calibrationBandBadge setFillColor:
            [NSColor colorWithWhite:1.0 alpha:0.05]];
    }
    self.calibrationTargetLabel.toolTip = self.calibrationTargetLabel.stringValue;
    self.calibrationTargetArtistLabel.toolTip =
        self.calibrationTargetArtistLabel.stringValue;
}

- (NSDictionary *)calibrationAnchorForCurrentTrackInAnchors:(NSDictionary *)anchors {
    if (self.currentTrackFilePath.length == 0 || anchors.count == 0) {
        return nil;
    }
    NSString *currentPath = [[self.currentTrackFilePath stringByStandardizingPath]
        stringByResolvingSymlinksInPath];
    for (id rawKey in anchors) {
        if (![rawKey isKindOfClass:[NSString class]]) continue;
        NSDictionary *item = anchors[rawKey];
        if (![item isKindOfClass:[NSDictionary class]]) continue;
        NSString *anchorKey = [[(NSString *)rawKey stringByStandardizingPath]
            stringByResolvingSymlinksInPath];
        if ([anchorKey isEqualToString:currentPath]) {
            return item;
        }
        NSString *anchorPath = [item[@"path"] isKindOfClass:[NSString class]]
            ? item[@"path"] : @"";
        if (anchorPath.length > 0) {
            NSString *resolvedAnchor = [[anchorPath stringByStandardizingPath]
                stringByResolvingSymlinksInPath];
            if ([resolvedAnchor isEqualToString:currentPath]) {
                return item;
            }
        }
    }
    NSString *title = [self.currentTrackTitle stringByTrimmingCharactersInSet:
        [NSCharacterSet whitespaceAndNewlineCharacterSet]];
    NSString *artist = [self.currentTrackArtist stringByTrimmingCharactersInSet:
        [NSCharacterSet whitespaceAndNewlineCharacterSet]];
    if (title.length == 0 || artist.length == 0) {
        return nil;
    }
    for (id rawValue in anchors.allValues) {
        if (![rawValue isKindOfClass:[NSDictionary class]]) continue;
        NSDictionary *item = rawValue;
        NSString *itemTitle = [item[@"title"] isKindOfClass:[NSString class]]
            ? item[@"title"] : @"";
        NSString *itemArtist = [item[@"artist"] isKindOfClass:[NSString class]]
            ? item[@"artist"] : @"";
        if ([itemTitle caseInsensitiveCompare:title] == NSOrderedSame
            && [itemArtist caseInsensitiveCompare:artist] == NSOrderedSame) {
            return item;
        }
    }
    return nil;
}

- (NSString *)calibrationBandForAnchor:(NSDictionary *)anchor {
    if (![anchor isKindOfClass:[NSDictionary class]] || anchor.count == 0) {
        return @"";
    }
    NSString *band = [anchor[@"band"] isKindOfClass:[NSString class]]
        ? [(NSString *)anchor[@"band"] lowercaseString] : @"";
    if ([band isEqualToString:@"low"]) return @"2";
    if ([band isEqualToString:@"mid"]) return @"3";
    if ([band isEqualToString:@"high"]) return @"5";
    NSInteger numericBand = band.integerValue;
    if (numericBand >= 1 && numericBand <= 5) {
        return [NSString stringWithFormat:@"%ld", (long)numericBand];
    }
    double target = [anchor[@"target_energy"] doubleValue];
    if (target < 0.30) return @"1";
    if (target < 0.50) return @"2";
    if (target < 0.70) return @"3";
    if (target < 0.88) return @"4";
    return @"5";
}

- (void)calibrateCurrentTrackLevel1:(id)sender {
    [self calibrateCurrentTrackWithTarget:0.20 band:@"1"];
}

- (void)calibrateCurrentTrackLevel2:(id)sender {
    [self calibrateCurrentTrackWithTarget:0.40 band:@"2"];
}

- (void)calibrateCurrentTrackLevel3:(id)sender {
    [self calibrateCurrentTrackWithTarget:0.60 band:@"3"];
}

- (void)calibrateCurrentTrackLevel4:(id)sender {
    [self calibrateCurrentTrackWithTarget:0.80 band:@"4"];
}

- (void)calibrateCurrentTrackLevel5:(id)sender {
    [self calibrateCurrentTrackWithTarget:0.95 band:@"5"];
}

- (void)calibrateCurrentTrackWithTarget:(double)target
                                   band:(NSString *)band {
    NSString *path = self.currentTrackFilePath ?: @"";
    if (path.length == 0
        || ![[NSFileManager defaultManager] fileExistsAtPath:path]) {
        [self showAlert:@"没有当前歌曲" informative:@"请先在 Serato 中装载一首歌曲。"];
        return;
    }
    NSString *targetText = [NSString stringWithFormat:@"%.2f", target];
    NSString *bpmText = [NSString stringWithFormat:@"%.2f", self.currentTrackBPM];
    __weak AppDelegate *weakSelf = self;
    dispatch_async(self.workerQueue, ^{
        AppDelegate *strongSelf = weakSelf;
        if (!strongSelf) return;
        NSString *output = nil;
        NSString *error = nil;
        NSInteger code = [strongSelf runPythonScript:ProjectPath(@"energy_calibration.py")
                                           arguments:@[
                                               @"set",
                                               @"--path", path,
                                               @"--target", targetText,
                                               @"--title", strongSelf.currentTrackTitle ?: @"",
                                               @"--artist", strongSelf.currentTrackArtist ?: @"",
                                               @"--bpm", bpmText,
                                               @"--genre", strongSelf.currentTrackGenre ?: @"",
                                               @"--band", band,
                                           ]
                                              output:&output
                                               error:&error];
        NSDictionary *payload = [strongSelf dictionaryFromOutput:output];
        dispatch_async(dispatch_get_main_queue(), ^{
            AppDelegate *mainSelf = weakSelf;
            if (!mainSelf) return;
            if (code != 0 || ![payload[@"ok"] boolValue]) {
                [mainSelf showToast:@"能量锚点保存失败"];
                return;
            }
            [mainSelf refreshCalibrationSummary];
            [mainSelf writeJSON:ProjectPath(@"state/recommendation_refresh.json")
                          value:@{@"requested_at": @([[NSDate date] timeIntervalSince1970])}];
            if ([payload[@"active"] boolValue]) {
                [mainSelf showToast:@"能量校准已启用"];
            } else {
                [mainSelf showToast:[NSString stringWithFormat:
                    @"已记录 %ld/50 · 还需 %ld 首启用",
                    (long)[payload[@"anchor_count"] integerValue],
                    (long)[payload[@"remaining"] integerValue]]];
            }
        });
    });
}

- (void)clearCurrentCalibration:(id)sender {
    NSString *path = self.currentTrackFilePath ?: @"";
    if (path.length == 0) {
        [self showToast:@"请先装载一首歌曲"];
        return;
    }
    __weak AppDelegate *weakSelf = self;
    dispatch_async(self.workerQueue, ^{
        AppDelegate *strongSelf = weakSelf;
        if (!strongSelf) return;
        NSString *output = nil;
        NSString *error = nil;
        NSInteger code = [strongSelf runPythonScript:ProjectPath(@"energy_calibration.py")
                                           arguments:@[@"clear", @"--path", path]
                                              output:&output
                                               error:&error];
        NSDictionary *payload = [strongSelf dictionaryFromOutput:output];
        dispatch_async(dispatch_get_main_queue(), ^{
            AppDelegate *mainSelf = weakSelf;
            if (!mainSelf) return;
            if (code != 0 || ![payload[@"ok"] boolValue]) {
                [mainSelf showToast:@"无法清除校准"];
                return;
            }
            [mainSelf refreshCalibrationSummary];
            [mainSelf writeJSON:ProjectPath(@"state/recommendation_refresh.json")
                          value:@{@"requested_at": @([[NSDate date] timeIntervalSince1970])}];
            [mainSelf showToast:@"已清除当前歌曲的校准"];
        });
    });
}

- (void)refreshBeatgridQualitySummary {
    NSDictionary *payload = [self readJSON:ProjectPath(@"state/beatgrid_quality.json")];
    NSDictionary *summary = [payload[@"summary"] isKindOfClass:[NSDictionary class]]
        ? payload[@"summary"] : @{};
    NSInteger count = [summary[@"recent_count"] integerValue];
    if (count <= 0) {
        self.beatgridQualitySummaryLabel.stringValue = @"尚未质检";
        self.beatgridQualityButton.enabled = NO;
        return;
    }
    self.beatgridQualitySummaryLabel.stringValue = [NSString stringWithFormat:
        @"最近 %ld 首 · 已修复 %ld · 需关注 %ld",
        (long)count,
        (long)[summary[@"repaired"] integerValue],
        (long)[summary[@"issues"] integerValue]];
    self.beatgridQualityButton.enabled = YES;
}

- (void)showScrollableDetailsWithTitle:(NSString *)title text:(NSString *)text {
    const CGFloat width = 420.0;
    const CGFloat height = 250.0;
    NSScrollView *scrollView = [[NSScrollView alloc] initWithFrame:NSMakeRect(0, 0, width, height)];
    scrollView.hasVerticalScroller = YES;
    scrollView.autohidesScrollers = YES;
    scrollView.borderType = NSBezelBorder;
    scrollView.drawsBackground = YES;
    scrollView.backgroundColor = [NSColor controlBackgroundColor];

    NSTextView *textView = [[NSTextView alloc] initWithFrame:NSMakeRect(0, 0, width, height)];
    textView.editable = NO;
    textView.selectable = YES;
    textView.drawsBackground = NO;
    textView.font = [NSFont systemFontOfSize:11.5 weight:NSFontWeightRegular];
    textView.textColor = [NSColor labelColor];
    textView.textContainerInset = NSMakeSize(9, 9);
    textView.minSize = NSMakeSize(0, height);
    textView.maxSize = NSMakeSize(CGFLOAT_MAX, CGFLOAT_MAX);
    textView.verticallyResizable = YES;
    textView.horizontallyResizable = NO;
    textView.autoresizingMask = NSViewWidthSizable;
    textView.textContainer.widthTracksTextView = YES;
    textView.textContainer.containerSize = NSMakeSize(width - 18, CGFLOAT_MAX);
    textView.string = text ?: @"";
    [textView.layoutManager ensureLayoutForTextContainer:textView.textContainer];
    NSRect used = [textView.layoutManager usedRectForTextContainer:textView.textContainer];
    textView.frame = NSMakeRect(0, 0, width, MAX(height, used.size.height + 18));
    scrollView.documentView = textView;

    NSAlert *alert = [[NSAlert alloc] init];
    alert.messageText = title ?: @"详情";
    alert.accessoryView = scrollView;
    [alert addButtonWithTitle:@"关闭"];
    RunAlertPreservingFrontmostApplication(alert);
}

- (void)showBeatgridQualityDetails:(id)sender {
    NSDictionary *payload = [self readJSON:ProjectPath(@"state/beatgrid_quality.json")];
    NSArray *recent = [payload[@"recent"] isKindOfClass:[NSArray class]]
        ? payload[@"recent"] : @[];
    if (recent.count == 0) {
        [self showAlert:@"暂无新歌质检记录" informative:@"导入并分析新歌后，这里会显示最近结果。"];
        return;
    }
    NSMutableArray<NSString *> *lines = [NSMutableArray array];
    NSInteger start = MAX(0, (NSInteger)recent.count - 10);
    for (NSInteger index = (NSInteger)recent.count - 1; index >= start; index--) {
        NSDictionary *item = [recent[index] isKindOfClass:[NSDictionary class]]
            ? recent[index] : @{};
        NSString *name = [item[@"name"] isKindOfClass:[NSString class]]
            ? item[@"name"] : @"";
        NSString *status = [item[@"status"] isKindOfClass:[NSString class]]
            ? item[@"status"] : @"";
        NSString *statusText = [status isEqualToString:@"rewritten"]
            ? @"已修复"
            : ([status isEqualToString:@"already_ok"] ? @"无需修复" : status);
        double bpm = [item[@"target_bpm"] doubleValue];
        double median = [item[@"median_abs_ms"] doubleValue];
        [lines addObject:[NSString stringWithFormat:
            @"%@｜%@｜%.1f BPM｜偏离 %.1f ms",
            name, statusText, bpm, median]];
    }
    [self showScrollableDetailsWithTitle:@"最近新歌网格质检"
                                    text:[lines componentsJoinedByString:@"\n"]];
}

- (void)refreshSessionSummary {
    NSDictionary *djSet = [self.recommendationPayload[@"dj_set"] isKindOfClass:[NSDictionary class]]
        ? self.recommendationPayload[@"dj_set"] : @{};
    NSDictionary *summary = [djSet[@"last_session_summary"] isKindOfClass:[NSDictionary class]]
        ? djSet[@"last_session_summary"] : @{};
    NSInteger played = [summary[@"played_count"] integerValue];
    NSInteger learned = [djSet[@"learned_sessions"] integerValue];
    if (played <= 0) {
        if (learned > 0) {
            self.sessionSummaryLabel.stringValue = [NSString stringWithFormat:
                @"已完成 %ld 场演出", (long)learned];
            self.sessionDetailsButton.enabled = YES;
        } else {
            self.sessionSummaryLabel.stringValue = @"尚未完成演出";
            self.sessionDetailsButton.enabled = NO;
        }
        return;
    }
    double fromBPM = [summary[@"bpm_start"] doubleValue];
    double toBPM = [summary[@"bpm_end"] doubleValue];
    double delta = [summary[@"energy_delta"] doubleValue];
    NSString *energyText = delta > 0.02 ? @"能量上升" : (delta < -0.02 ? @"能量下降" : @"能量维持");
    NSMutableArray<NSString *> *parts = [NSMutableArray arrayWithObjects:
        [NSString stringWithFormat:@"%ld 首", (long)played],
        [NSString stringWithFormat:@"%ld 次接歌",
         (long)[summary[@"transition_count"] integerValue]],
        nil];
    if (fromBPM > 0.0 || toBPM > 0.0) {
        [parts addObject:[NSString stringWithFormat:@"%.0f→%.0f BPM", fromBPM, toBPM]];
    }
    [parts addObject:energyText];
    self.sessionSummaryLabel.stringValue = [parts componentsJoinedByString:@" · "];
    self.sessionDetailsButton.enabled = YES;
}

- (void)showLastSessionDetails:(id)sender {
    [self loadSessionHistoryWithExtraArguments:@[]
                                      selectId:nil
                                    showWindow:YES
                                  successToast:nil
                                  failureToast:@"无法读取演出历史"];
}

- (void)loadSessionHistoryWithExtraArguments:(NSArray<NSString *> *)extraArguments
                                    selectId:(NSString *)sessionId
                                  showWindow:(BOOL)showWindow
                                successToast:(NSString *)successToast
                                failureToast:(NSString *)failureToast {
    __weak AppDelegate *weakSelf = self;
    dispatch_async(self.workerQueue, ^{
        AppDelegate *strongSelf = weakSelf;
        if (!strongSelf) return;
        NSString *htmlPath = ProjectPath(@"state/session_history.html");
        [[NSFileManager defaultManager] createDirectoryAtPath:[htmlPath stringByDeletingLastPathComponent]
                                  withIntermediateDirectories:YES
                                                   attributes:nil
                                                        error:nil];
        NSMutableArray<NSString *> *arguments = [NSMutableArray arrayWithArray:extraArguments ?: @[]];
        [arguments addObjectsFromArray:@[@"--html-out", htmlPath]];
        NSString *output = nil;
        NSString *error = nil;
        NSInteger code = [strongSelf runPythonScript:ProjectPath(@"session_history.py")
                                           arguments:arguments
                                              output:&output
                                               error:&error];
        NSDictionary *payload = code == 0 ? [strongSelf dictionaryFromOutput:output] : nil;
        dispatch_async(dispatch_get_main_queue(), ^{
            AppDelegate *mainSelf = weakSelf;
            if (!mainSelf) return;
            if (code != 0 || ![payload[@"ok"] boolValue]
                || ![[NSFileManager defaultManager] fileExistsAtPath:htmlPath]) {
                NSString *message = [payload[@"error"] isKindOfClass:[NSString class]]
                    ? payload[@"error"] : failureToast;
                [mainSelf showToast:message ?: @"无法读取演出历史"];
                return;
            }
            CrateFlowSessionHistoryWindowController *controller = mainSelf.sessionHistoryWindowController;
            BOOL created = NO;
            if (!controller) {
                controller = [[CrateFlowSessionHistoryWindowController alloc] init];
                mainSelf.sessionHistoryWindowController = controller;
                created = YES;
            }
            controller.hostWindow = mainSelf.window;
            __weak AppDelegate *weakSelf2 = mainSelf;
            controller.onEditSession = ^(NSDictionary *session) {
                [weakSelf2 promptEditSession:session];
            };
            controller.onDeleteSession = ^(NSDictionary *session) {
                [weakSelf2 confirmDeleteSession:session];
            };
            if (showWindow || created) {
                [controller showHistoryAtPath:htmlPath selectedId:sessionId];
            } else {
                [controller reloadHistoryAtPath:htmlPath selectedId:sessionId];
            }
            if (successToast.length > 0) {
                [mainSelf showToast:successToast];
            }
            if (extraArguments.count > 0) {
                [mainSelf refreshRecommendationsNow:nil];
            }
        });
    });
}

- (void)promptEditSession:(NSDictionary *)session {
    NSString *sessionId = [session[@"id"] isKindOfClass:[NSString class]] ? session[@"id"] : @"";
    if (sessionId.length == 0) {
        return;
    }
    NSDate *defaultDate = [self dateFromEventDateString:session[@"date"]] ?: [NSDate date];
    NSString *name = nil;
    NSString *venue = nil;
    NSDate *date = nil;
    if (![self presentSessionMetaPromptWithTitle:@"编辑演出信息"
        informative:@"修改演出名称、日期和地点，保存后会立即更新「演出历史」。"
        confirmTitle:@"保存"
        defaultName:session[@"name"]
        defaultDate:defaultDate
        defaultVenue:session[@"venue"]
        name:&name
        date:&date
        venue:&venue]) {
        return;
    }
    [self loadSessionHistoryWithExtraArguments:@[
        @"--update", sessionId,
        @"--name", name ?: @"",
        @"--date", [self eventDateStringFromDate:date],
        @"--venue", venue ?: @"",
    ]
                                      selectId:sessionId
                                    showWindow:NO
                                  successToast:@"已更新演出信息"
                                  failureToast:@"无法更新演出信息"];
}

- (void)confirmDeleteSession:(NSDictionary *)session {
    NSString *sessionId = [session[@"id"] isKindOfClass:[NSString class]] ? session[@"id"] : @"";
    if (sessionId.length == 0) {
        return;
    }
    NSString *name = [session[@"name"] isKindOfClass:[NSString class]] ? session[@"name"] : @"";
    if (name.length == 0) {
        name = @"这场演出";
    }
    NSAlert *alert = [[NSAlert alloc] init];
    alert.messageText = @"删除这场演出？";
    alert.informativeText = [NSString stringWithFormat:
        @"「%@」会从演出历史中移除，相关的学习统计也会同步更新，此操作不可撤销。", name];
    [alert addButtonWithTitle:@"删除"];
    [alert addButtonWithTitle:@"取消"];
    NSButton *deleteButton = alert.buttons.firstObject;
    if ([deleteButton respondsToSelector:@selector(setHasDestructiveAction:)]) {
        deleteButton.hasDestructiveAction = YES;
    }
    if (RunAlertPreservingFrontmostApplicationResponse(alert) != NSAlertFirstButtonReturn) {
        return;
    }
    [self loadSessionHistoryWithExtraArguments:@[@"--delete", sessionId]
                                      selectId:nil
                                    showWindow:NO
                                  successToast:@"已删除演出记录"
                                  failureToast:@"无法删除演出记录"];
}

- (void)runPreflightCheck:(id)sender {
    if (!self.preflightButton.enabled) {
        return;
    }
    self.preflightButton.enabled = NO;
    self.preflightSummaryLabel.stringValue = @"正在体检…";
    __weak AppDelegate *weakSelf = self;
    dispatch_async(self.workerQueue, ^{
        AppDelegate *strongSelf = weakSelf;
        if (!strongSelf) return;
        NSString *output = nil;
        NSString *error = nil;
        NSInteger code = [strongSelf runPythonScript:ProjectPath(@"preflight_check.py")
                                           arguments:@[@"--json"]
                                              output:&output
                                               error:&error];
        NSDictionary *payload = [strongSelf dictionaryFromOutput:output];
        dispatch_async(dispatch_get_main_queue(), ^{
            AppDelegate *mainSelf = weakSelf;
            if (!mainSelf) return;
            mainSelf.preflightButton.enabled = YES;
            if (code != 0 || ![payload isKindOfClass:[NSDictionary class]]
                || ![payload[@"ok"] boolValue]) {
                NSString *message = payload[@"error"] ?: error ?: @"未知错误";
                mainSelf.preflightSummaryLabel.stringValue = @"体检失败";
                [mainSelf showAlert:@"演出前体检失败" informative:message];
                return;
            }
            NSArray *items = [payload[@"items"] isKindOfClass:[NSArray class]]
                ? payload[@"items"] : @[];
            NSInteger errorCount = 0;
            NSInteger warnCount = 0;
            NSMutableArray<NSString *> *lines = [NSMutableArray array];
            NSDictionary *tags = @{
                @"error": @"✕ 严重",
                @"warn": @"! 提醒",
                @"ok": @"✓ 通过",
            };
            for (NSString *level in @[@"error", @"warn", @"ok"]) {
                for (NSDictionary *item in items) {
                    if (![item isKindOfClass:[NSDictionary class]]) continue;
                    if (![item[@"level"] isEqual:level]) continue;
                    if ([level isEqualToString:@"error"]) errorCount++;
                    if ([level isEqualToString:@"warn"]) warnCount++;
                    [lines addObject:[NSString stringWithFormat:@"%@｜%@：%@",
                        tags[level] ?: level,
                        item[@"title"] ?: @"",
                        item[@"detail"] ?: @""]];
                    NSArray *examples = [item[@"examples"] isKindOfClass:[NSArray class]]
                        ? item[@"examples"] : @[];
                    for (NSString *example in examples) {
                        [lines addObject:[NSString stringWithFormat:@"      · %@", example]];
                    }
                }
            }
            if (errorCount > 0) {
                mainSelf.preflightSummaryLabel.stringValue = [NSString stringWithFormat:
                    @"%ld 项严重 · %ld 项提醒 · 建议先处理",
                    (long)errorCount, (long)warnCount];
            } else if (warnCount > 0) {
                mainSelf.preflightSummaryLabel.stringValue = [NSString stringWithFormat:
                    @"%ld 项提醒 · 可以上台", (long)warnCount];
            } else {
                mainSelf.preflightSummaryLabel.stringValue = @"全部通过 · 可以上台";
            }
            [mainSelf showScrollableDetailsWithTitle:@"演出前体检"
                                               text:[lines componentsJoinedByString:@"\n"]];
        });
    });
}

- (void)exportSessionProfile:(id)sender {
    NSSavePanel *panel = [NSSavePanel savePanel];
    panel.title = @"导出演出档案";
    panel.prompt = @"导出";
    NSDateFormatter *formatter = [[NSDateFormatter alloc] init];
    formatter.dateFormat = @"yyyy-MM-dd";
    panel.nameFieldStringValue = [NSString stringWithFormat:@"CrateFlow-演出档案-%@.crateflow.json",
                                  [formatter stringFromDate:[NSDate date]]];
    panel.allowedContentTypes = @[UTTypeJSON];
    panel.canCreateDirectories = YES;
    __weak AppDelegate *weakSelf = self;
    [panel beginSheetModalForWindow:self.window completionHandler:^(NSModalResponse response) {
        if (response != NSModalResponseOK || !panel.URL) {
            return;
        }
        AppDelegate *strongSelf = weakSelf;
        if (!strongSelf) return;
        NSString *path = panel.URL.path;
        dispatch_async(strongSelf.workerQueue, ^{
            AppDelegate *workerSelf = weakSelf;
            if (!workerSelf) return;
            NSString *output = nil;
            NSString *error = nil;
            NSInteger code = [workerSelf runPythonScript:ProjectPath(@"profile_transfer.py")
                                               arguments:@[@"--export", path]
                                                  output:&output
                                                   error:&error];
            NSDictionary *payload = [workerSelf dictionaryFromOutput:output];
            dispatch_async(dispatch_get_main_queue(), ^{
                AppDelegate *mainSelf = weakSelf;
                if (!mainSelf) return;
                if (code != 0 || ![payload isKindOfClass:[NSDictionary class]]
                    || ![payload[@"ok"] boolValue]) {
                    [mainSelf showAlert:@"导出演出档案失败"
                            informative:payload[@"error"] ?: error ?: @"未知错误"];
                    return;
                }
                NSDictionary *summary = payload[@"summary"];
                if (![summary isKindOfClass:[NSDictionary class]]) summary = @{};
                [mainSelf showAlert:@"已导出演出档案"
                        informative:[NSString stringWithFormat:
                            @"%ld 场演出 · %ld 首歌 · %ld 条推荐反馈 · %ld 个能量锚点\n\n已保存到：%@",
                            (long)[summary[@"sessions"] integerValue],
                            (long)[summary[@"tracks"] integerValue],
                            (long)[summary[@"feedback_pairs"] integerValue],
                            (long)[summary[@"calibration_anchors"] integerValue],
                            path]];
            });
        });
    }];
}

- (void)importSessionProfile:(id)sender {
    NSOpenPanel *panel = [NSOpenPanel openPanel];
    panel.title = @"导入演出档案";
    panel.prompt = @"选择";
    panel.canChooseFiles = YES;
    panel.canChooseDirectories = NO;
    panel.allowsMultipleSelection = NO;
    panel.allowedContentTypes = @[UTTypeJSON];
    __weak AppDelegate *weakSelf = self;
    [panel beginSheetModalForWindow:self.window completionHandler:^(NSModalResponse response) {
        if (response != NSModalResponseOK || !panel.URL) {
            return;
        }
        AppDelegate *strongSelf = weakSelf;
        if (!strongSelf) return;
        NSString *path = panel.URL.path;
        dispatch_async(strongSelf.workerQueue, ^{
            AppDelegate *workerSelf = weakSelf;
            if (!workerSelf) return;
            NSString *output = nil;
            NSString *error = nil;
            NSInteger code = [workerSelf runPythonScript:ProjectPath(@"profile_transfer.py")
                                               arguments:@[@"--preview-import", path]
                                                  output:&output
                                                   error:&error];
            NSDictionary *preview = [workerSelf dictionaryFromOutput:output];
            dispatch_async(dispatch_get_main_queue(), ^{
                AppDelegate *mainSelf = weakSelf;
                if (!mainSelf) return;
                if (code != 0 || ![preview isKindOfClass:[NSDictionary class]]
                    || ![preview[@"ok"] boolValue]) {
                    [mainSelf showAlert:@"无法导入演出档案"
                            informative:preview[@"error"] ?: error ?: @"未知错误"];
                    return;
                }
                NSDictionary *summary = preview[@"summary"];
                if (![summary isKindOfClass:[NSDictionary class]]) summary = @{};
                NSDictionary *stats = preview[@"preview"];
                if (![stats isKindOfClass:[NSDictionary class]]) stats = @{};
                if (![stats[@"changed"] boolValue]) {
                    [mainSelf showAlert:@"无需导入"
                            informative:@"这台电脑已包含该演出档案中的全部记录，没有新增内容。"];
                    return;
                }
                NSString *message = [NSString stringWithFormat:
                    @"档案包含 %ld 场演出 · %ld 首歌 · %ld 条推荐反馈 · %ld 个能量锚点。\n\n"
                    @"本次将新增 %ld 场演出、合并 %ld 条反馈、新增 %ld 个能量锚点。\n"
                    @"导入前会自动备份当前数据。",
                    (long)[summary[@"sessions"] integerValue],
                    (long)[summary[@"tracks"] integerValue],
                    (long)[summary[@"feedback_pairs"] integerValue],
                    (long)[summary[@"calibration_anchors"] integerValue],
                    (long)[stats[@"sessions_added"] integerValue] + (long)[stats[@"sessions_updated"] integerValue],
                    (long)[stats[@"feedback_added"] integerValue] + (long)[stats[@"feedback_merged"] integerValue],
                    (long)[stats[@"anchors_added"] integerValue] + (long)[stats[@"anchors_updated"] integerValue]];
                NSAlert *alert = [[NSAlert alloc] init];
                alert.messageText = @"导入演出档案";
                alert.informativeText = message;
                [alert addButtonWithTitle:@"导入"];
                [alert addButtonWithTitle:@"取消"];
                if (RunAlertPreservingFrontmostApplicationResponse(alert) != NSAlertFirstButtonReturn) {
                    return;
                }
                dispatch_async(mainSelf.workerQueue, ^{
                    AppDelegate *applySelf = weakSelf;
                    if (!applySelf) return;
                    NSString *applyOut = nil;
                    NSString *applyErr = nil;
                    NSInteger applyCode = [applySelf runPythonScript:ProjectPath(@"profile_transfer.py")
                                                           arguments:@[@"--import", path]
                                                              output:&applyOut
                                                               error:&applyErr];
                    NSDictionary *result = [applySelf dictionaryFromOutput:applyOut];
                    dispatch_async(dispatch_get_main_queue(), ^{
                        AppDelegate *doneSelf = weakSelf;
                        if (!doneSelf) return;
                        if (applyCode != 0 || ![result isKindOfClass:[NSDictionary class]]
                            || ![result[@"ok"] boolValue]) {
                            [doneSelf showAlert:@"导入演出档案失败"
                                    informative:result[@"error"] ?: applyErr ?: @"未知错误"];
                            return;
                        }
                        NSDictionary *merged = result[@"summary"];
                        if (![merged isKindOfClass:[NSDictionary class]]) merged = @{};
                        [doneSelf showAlert:@"已导入演出档案"
                                informative:[NSString stringWithFormat:
                                    @"现在共有 %ld 场演出 · %ld 首歌 · %ld 条推荐反馈 · %ld 个能量锚点。",
                                    (long)[merged[@"sessions"] integerValue],
                                    (long)[merged[@"tracks"] integerValue],
                                    (long)[merged[@"feedback_pairs"] integerValue],
                                    (long)[merged[@"calibration_anchors"] integerValue]]];
                        [doneSelf refreshRecommendationsNow:nil];
                    });
                });
            });
        });
    }];
}

#pragma mark - USB export

- (void)refreshUSBVolumes {
    NSArray<NSURLResourceKey> *keys = @[
        NSURLVolumeNameKey,
        NSURLVolumeIsLocalKey,
        NSURLVolumeIsRemovableKey,
        NSURLVolumeIsEjectableKey,
        NSURLVolumeAvailableCapacityKey,
        NSURLVolumeTotalCapacityKey,
    ];
    NSArray<NSURL *> *urls = [[NSFileManager defaultManager]
        mountedVolumeURLsIncludingResourceValuesForKeys:keys
                                                 options:NSVolumeEnumerationSkipHiddenVolumes];
    NSMutableArray<NSDictionary *> *volumes = [NSMutableArray array];
    DASessionRef diskSession = DASessionCreate(kCFAllocatorDefault);
    for (NSURL *url in urls) {
        NSString *path = url.path;
        if ([path isEqualToString:@"/"] || [path hasPrefix:@"/System/Volumes/"]) {
            continue;
        }
        NSDictionary<NSURLResourceKey, id> *values = [url resourceValuesForKeys:keys error:nil];
        BOOL local = [values[NSURLVolumeIsLocalKey] boolValue];
        NSString *name = values[NSURLVolumeNameKey] ?: url.lastPathComponent;
        if (!local
            || [name isEqualToString:@"Macintosh HD"]
            || [name isEqualToString:@"Recovery"]) {
            continue;
        }
        BOOL isDiskImage = NO;
        if (diskSession) {
            DADiskRef disk = DADiskCreateFromVolumePath(
                kCFAllocatorDefault, diskSession, (__bridge CFURLRef)url);
            if (disk) {
                NSDictionary *description = CFBridgingRelease(DADiskCopyDescription(disk));
                NSString *protocol = description[(__bridge NSString *)kDADiskDescriptionDeviceProtocolKey];
                NSString *model = description[(__bridge NSString *)kDADiskDescriptionDeviceModelKey];
                isDiskImage = [protocol isEqualToString:@"Virtual Interface"]
                    || [model isEqualToString:@"Disk Image"];
                CFRelease(disk);
            }
        }
        if (isDiskImage) {
            continue;
        }
        long long available = [values[NSURLVolumeAvailableCapacityKey] longLongValue];
        long long total = [values[NSURLVolumeTotalCapacityKey] longLongValue];
        [volumes addObject:@{
            @"url": url,
            @"name": name,
            @"path": path,
            @"available": @(available),
            @"total": @(total),
        }];
    }
    if (diskSession) {
        CFRelease(diskSession);
    }
    self.usbVolumes = volumes;
    self.selectedUSBVolume = volumes.firstObject;
    self.usbButton.enabled = !self.usbExportInFlight && !self.uiBatchRunning;

    if (volumes.count == 0) {
        self.usbSummaryLabel.stringValue = @"未检测到 U 盘";
        self.usbPathLabel.stringValue = @"";
    } else if (volumes.count == 1) {
        NSDictionary *volume = volumes.firstObject;
        self.usbSummaryLabel.stringValue = [NSString stringWithFormat:@"%@ · 可用 %@ / 共 %@",
                                            volume[@"name"],
                                            FormatBytes([volume[@"available"] longLongValue]),
                                            FormatBytes([volume[@"total"] longLongValue])];
        self.usbPathLabel.stringValue = @"";
    } else {
        self.usbSummaryLabel.stringValue = [NSString stringWithFormat:@"检测到 %@ 个可移动磁盘", IntegerText(volumes.count)];
        self.usbPathLabel.stringValue = @"";
    }
    self.usbPathLabel.hidden = YES;
}

- (void)exportToUSB:(id)sender {
    [self refreshUSBVolumes];
    if (self.usbVolumes.count == 0) {
        [self showAlert:@"没有检测到 U 盘" informative:@"请插入可写的 U 盘后重试。"];
        return;
    }
    if (self.usbVolumes.count > 1) {
        NSAlert *picker = [[NSAlert alloc] init];
        picker.messageText = @"选择目标 U 盘";
        picker.informativeText = @"曲库会写入所选磁盘的根目录。";
        NSPopUpButton *popup = [[NSPopUpButton alloc] initWithFrame:NSMakeRect(0, 0, 360, 26) pullsDown:NO];
        for (NSDictionary *volume in self.usbVolumes) {
            [popup addItemWithTitle:[NSString stringWithFormat:@"%@ · %@（可用 %@）",
                                     volume[@"name"], volume[@"path"],
                                     FormatBytes([volume[@"available"] longLongValue])]];
        }
        picker.accessoryView = popup;
        [picker addButtonWithTitle:@"下一步"];
        [picker addButtonWithTitle:@"取消"];
        if ([picker runModal] != NSAlertFirstButtonReturn) {
            return;
        }
        NSInteger index = popup.indexOfSelectedItem;
        if (index < 0 || index >= (NSInteger)self.usbVolumes.count) {
            return;
        }
        self.selectedUSBVolume = self.usbVolumes[index];
    }

    NSDictionary *volume = self.selectedUSBVolume;
    NSString *drivePath = volume[@"path"];
    self.usbExportInFlight = YES;
    self.usbButton.enabled = NO;
    self.autoSwitch.enabled = NO;
    self.deleteSourceButton.enabled = NO;
    self.usbProgressBar.hidden = NO;
    self.usbProgressBar.doubleValue = 0;
    self.usbProgressLabel.hidden = NO;
    self.usbProgressLabel.stringValue = @"正在检查 U 盘和曲库差异…";
    self.usbSummaryLabel.stringValue = @"正在执行导出前检查";

    __weak AppDelegate *weakSelf = self;
    dispatch_async(self.workerQueue, ^{
        AppDelegate *strongSelf = weakSelf;
        if (!strongSelf) return;
        NSString *output = nil;
        NSString *error = nil;
        NSInteger code = [strongSelf runPythonScript:ProjectPath(@"usb_export.py")
                                           arguments:@[@"--drive", drivePath, @"--dry-run"]
                                              output:&output
                                               error:&error];
        NSDictionary *payload = [strongSelf dictionaryFromOutput:output];
        dispatch_async(dispatch_get_main_queue(), ^{
            AppDelegate *mainSelf = weakSelf;
            if (!mainSelf) return;
            if (code != 0 || ![payload[@"ok"] boolValue]) {
                mainSelf.usbExportInFlight = NO;
                mainSelf.usbButton.enabled = YES;
                mainSelf.autoSwitch.enabled = mainSelf.autoEnabled && !mainSelf.uiBatchRunning;
                mainSelf.usbProgressBar.hidden = YES;
                mainSelf.usbProgressLabel.hidden = YES;
                NSString *message = payload[@"error"] ?: error ?: @"导出前检查失败";
                [mainSelf showAlert:@"无法开始 U 盘转换" informative:message];
                [mainSelf refreshUSBVolumes];
                return;
            }
            long long wouldCopy = [payload[@"would_copy_tracks"] longLongValue];
            long long wouldBytes = [payload[@"would_copy_bytes"] longLongValue];
            long long skipped = [payload[@"skipped_tracks"] longLongValue];
            long long available = [volume[@"available"] longLongValue];
            NSAlert *confirm = [[NSAlert alloc] init];
            confirm.messageText = @"转换曲库到 U 盘？";
            confirm.informativeText = [NSString stringWithFormat:
                @"目标：%@\n需要复制：%ld 首（%@）\n无需复制：%ld 首\n可用空间：%@\n\n"
                @"将复制歌曲并重建 U 盘内的 _Serato_、Subcrates 和 database V2，完成后会自动校验。",
                drivePath,
                (long)wouldCopy,
                FormatBytes(wouldBytes),
                (long)skipped,
                FormatBytes(available)];
            [confirm addButtonWithTitle:@"开始转换"];
            [confirm addButtonWithTitle:@"取消"];
            if ([confirm runModal] != NSAlertFirstButtonReturn) {
                mainSelf.usbExportInFlight = NO;
                mainSelf.usbButton.enabled = YES;
                mainSelf.autoSwitch.enabled = mainSelf.autoEnabled && !mainSelf.uiBatchRunning;
                mainSelf.usbProgressBar.hidden = YES;
                mainSelf.usbProgressLabel.hidden = YES;
                [mainSelf refreshUSBVolumes];
                return;
            }
            [mainSelf startUSBExportToDrive:drivePath];
        });
    });
}

- (void)startUSBExportToDrive:(NSString *)drivePath {
    self.activeUSBExportPath = drivePath;
    self.usbExportInFlight = YES;
    self.usbButton.enabled = NO;
    self.autoSwitch.enabled = NO;
    self.deleteSourceButton.enabled = NO;
    self.usbProgressBar.hidden = NO;
    self.usbProgressBar.doubleValue = 0;
    self.usbProgressLabel.hidden = NO;
    self.usbProgressLabel.stringValue = @"正在扫描曲库…";
    self.usbSummaryLabel.stringValue = @"正在准备 U 盘导出";
    self.usbPollTimer = [NSTimer timerWithTimeInterval:0.6
                                                 target:self
                                               selector:@selector(pollUSBExport)
                                               userInfo:nil
                                                repeats:YES];
    [[NSRunLoop mainRunLoop] addTimer:self.usbPollTimer forMode:NSRunLoopCommonModes];
    __weak AppDelegate *weakSelf = self;
    dispatch_async(self.workerQueue, ^{
        AppDelegate *strongSelf = weakSelf;
        if (!strongSelf) return;
        NSString *output = nil;
        NSString *error = nil;
        NSInteger code = [strongSelf runPythonScript:ProjectPath(@"usb_export.py")
                                           arguments:@[@"--drive", drivePath]
                                              output:&output
                                               error:&error];
        NSDictionary *payload = [strongSelf dictionaryFromOutput:output];
        dispatch_async(dispatch_get_main_queue(), ^{
            AppDelegate *mainSelf = weakSelf;
            if (!mainSelf) return;
            [mainSelf finishUSBExportWithPayload:payload code:code error:error];
        });
    });
}

- (void)pollUSBExport {
    if (!self.usbExportInFlight) {
        return;
    }
    NSDictionary *progress = [self readJSON:ProjectPath(@"state/usb_export.json")];
    if (progress.count == 0) {
        return;
    }
    double total = [progress[@"total_bytes"] doubleValue];
    double processed = [progress[@"processed_bytes"] doubleValue];
    double percent = total > 0 ? MIN(100.0, processed / total * 100.0) : 0.0;
    self.usbProgressBar.doubleValue = percent;
    NSString *stage = progress[@"stage"];
    if ([stage isEqualToString:@"scanning"]) {
        self.usbProgressLabel.stringValue = @"正在扫描曲库…";
    } else if ([stage isEqualToString:@"copying"]) {
        NSString *current = progress[@"current_file"];
        self.usbProgressLabel.stringValue = [NSString stringWithFormat:
            @"%.0f%% · %@ / %@%@",
            percent,
            FormatBytes((long long)processed),
            FormatBytes((long long)total),
            current.length > 0 ? [NSString stringWithFormat:@" · %@", current] : @""];
    } else if ([stage isEqualToString:@"writing_serato_library"]) {
        self.usbProgressLabel.stringValue = @"正在写入 Serato 便携曲库…";
    }
}

- (void)finishUSBExportWithPayload:(NSDictionary *)payload
                              code:(NSInteger)code
                             error:(NSString *)error {
    [self.usbPollTimer invalidate];
    self.usbPollTimer = nil;
    self.usbExportInFlight = NO;
    self.usbButton.enabled = YES;
    self.autoSwitch.enabled = self.autoEnabled && !self.uiBatchRunning;
    self.usbButton.enabled = !self.uiBatchRunning;
    NSDictionary *netease = self.storageReport[@"netease"];
    self.deleteSourceButton.enabled =
        [netease[@"source_count"] longLongValue] > 0 && !self.uiBatchRunning;

    if (code == 0 && payload && [payload[@"ok"] boolValue]) {
        self.usbProgressBar.doubleValue = 100;
        self.usbProgressLabel.stringValue = @"转换完成，可直接在另一台电脑的 Serato 中使用";
        NSString *summary = [NSString stringWithFormat:@"已写入 %@ 首 · %@ 个 Crate",
                             IntegerText([payload[@"total_tracks"] longLongValue]),
                             IntegerText([payload[@"crates"] longLongValue])];
        [self showAlert:@"U 盘转换完成"
             informative:[NSString stringWithFormat:
                @"已写入 %@ 首歌曲、%@ 个 Crate。\n复制 %@ 首，跳过未变化的 %@ 首。\n"
                @"校验：%@\n\n"
                @"可在安全推出 U 盘后连接到其他电脑使用。",
                IntegerText([payload[@"total_tracks"] longLongValue]),
                IntegerText([payload[@"crates"] longLongValue]),
                IntegerText([payload[@"copied_tracks"] longLongValue]),
                IntegerText([payload[@"skipped_tracks"] longLongValue]),
                [payload[@"verification"][@"ok"] boolValue] ? @"通过" : @"未通过"]];
        [self refreshUSBVolumes];
        self.usbSummaryLabel.stringValue = summary;
    } else {
        NSString *message = payload[@"error"] ?: error ?: @"U 盘导出失败";
        self.usbProgressLabel.stringValue = message;
        self.usbSummaryLabel.stringValue = @"U 盘转换未完成";
        [self showAlert:@"U 盘转换未完成" informative:message];
        [self refreshUSBVolumes];
    }
}

#pragma mark - Misc actions

- (void)openSeratoOutput:(id)sender {
    NSString *output = ConfiguredOutputDir();
    [[NSFileManager defaultManager] createDirectoryAtPath:output
                              withIntermediateDirectories:YES
                                               attributes:nil
                                                    error:nil];
    [[NSWorkspace sharedWorkspace] openURL:[NSURL fileURLWithPath:output]];
}

- (void)showHelp:(id)sender {
    NSString *help =
        @"悬浮窗\n"
        @"窗口默认置顶并跨桌面显示，打开 Serato 时也可以直接点击。"
        @"平时以悬浮图标显示，点击图标展开完整面板，再点击左上角应用图标即可收起。"
        @"拖动标题栏的拖动柄可移动面板，拖动悬浮图标可移动图标位置。"
        @"右上角齿轮会自动检测 Serato 和曲库，也可手动覆盖 App 路径；"
        @"网易云目录、输出目录和 Crate 名称均可修改；"
        @"图钉可取消或恢复置顶。\n\n"
        @"下一首推荐\n"
        @"顶部同一行可切换“BPM 递增主推荐”“同 BPM 平替”和“新歌”，只显示当前选中项，"
        @"后台也只计算当前项。递增推荐覆盖当前曲目 BPM 到 +10 BPM，最多 5 首，"
        @"会按速度区间分段挑选并从低到高排列，避免多首推荐挤在同一个 BPM。"
        @"优先保持能量和风格接近；同 BPM 平替保留当前 BPM ±5 的速度匹配。"
        @"半速/倍速歌曲按换算后的实际混音 BPM 计算。"
        @"推荐行首行显示歌名和 BPM，下一行显示歌手。"
        @"能量由 Essentia 音频模型结合情绪、派对感、攻击性、放松度、可舞性与声学特征判断，"
        @"而不是只看 BPM。点击推荐行的信息按钮可查看完整原因，右键可反馈适合、不适合或不再推荐。"
        @"双击推荐行会加载到当前推荐来源的对侧 Deck："
        @"D1↔D2、D3↔D4，只装载不播放；仍可直接拖拽到任意 Deck，"
        @"或单击推荐行复制文件路径。\n\n"
        @"变速 Beatgrid\n"
        @"只处理新下载并进入自动转换批次的新歌，不扫描之前已有的旧歌。Serato 完成原生分析后，后台会检测明显变速，"
        @"使用神经节拍与 1ms 瞬态校准写入动态 Serato BeatGrid；"
        @"恒定 BPM 自动跳过。重新载入曲目后生效。\n\n"
        @"自动流程\n"
        @"首次打开需要先完成右上角设置和两项权限引导，完成后会自动开始监听。\n"
        @"Serato 已打开：只把刚下载的新歌热导入目标 Crate，不碰界面、"
        @"不关闭当前会话，也不影响正在播放。\n"
        @"Serato 未打开：后台完成导入，并自动调用 Serato 自带的“分析文件”，"
        @"再完成低 BPM 转换和变速 BeatGrid 校准；新歌保留在“新歌存放”Crate，不做自动归类；"
        @"结束后自动关闭后台 Serato。\n\n"
        @"任务中心与能量校准\n"
        @"Serato 关闭时，后台会在独立进程逐首完成 Essentia 全库能量分析，可在任务中心暂停或继续。"
        @"分析结果会持久化；进入演出前重启应用即可直接复用缓存，不会加载 Essentia 模型内存。"
        @"在“我的”里可把当前选中唱盘的歌曲标为低能、中能或高能；至少标满 50 首且低、中、高三档都有样本后才会启用校准。\n\n"
        @"演出记录\n"
        @"开始本次演出后自动记录曲目、接歌次数、BPM 和能量变化；结束时填写演出名称、日期和地点（自动推荐名称与日期，地点选填），"
        @"之后点击“最近演出”右侧按钮可打开“演出历史”窗口，"
        @"逐场查看曲目顺序、每首歌的 BPM/能量/风格，以及每次接歌的 BPM、能量与风格变化；"
        @"在演出历史右上角可编辑该场的名称、日期与地点，或删除这一场演出。"
        @"换电脑时点击“最近演出”旁的导出按钮保存演出档案，在新电脑上导入即可迁移演出记录、"
        @"推荐反馈与能量校准；导入前会自动备份当前数据。\n\n"
        @"演出前体检\n"
        @"在“我的”里点击“演出前体检”，会检查缺失文件、缺少 BPM 的歌曲、低 BPM 歌曲、能量分析覆盖、"
        @"BeatGrid 质检、新歌存放 Crate 以及待整理新歌。\n\n"
        @"权限\n"
        @"首次启动会显示带状态检查的引导页。自动点击 Serato 内置“分析文件”"
        @"需要“辅助功能”和“屏幕录制”授权；授权完成后引导会自动继续。"
        @"每台新 Mac 都需要重新授权。\n\n"
        @"新歌发现\n"
        @"“网易云新歌推荐与下载”默认关闭，可在右上角设置中手动启用；"
        @"请只下载你有权使用的内容，应用不会绕过会员或版权限制。\n\n"
        @"转换前歌曲文件\n"
        @"面板只显示文件数量、目录大小和可删除大小，不显示本地路径。"
        @"删除按钮只删除设置中网易云目录里的 NCM、歌词和已处理文件，"
        @"不会删除 Serato 曲库。\n\n"
        @"转换到 U 盘\n"
        @"会在 U 盘写入 Tracks、_Serato_/Subcrates 和 _Serato_/database V2。"
        @"转换前会先检查增量文件和剩余空间，转换后自动校验歌曲文件、数据库与 Crate。"
        @"Hot Cue、Beatgrid 存在音频的 Serato 标签中，会随文件一起复制。";
    if (!self.helpWindowController) {
        self.helpWindowController =
            [[CrateFlowHelpWindowController alloc] initWithHelpText:help];
    }
    self.helpWindowController.hostWindow = self.window;
    [self.helpWindowController showHelp];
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
    NSString *directory = [path stringByDeletingLastPathComponent];
    [[NSFileManager defaultManager] createDirectoryAtPath:directory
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
    RunAlertPreservingFrontmostApplication(alert);
}

@end

int main(int argc, const char *argv[]) {
    @autoreleasepool {
        NSApplication *app = [NSApplication sharedApplication];
        [app setActivationPolicy:NSApplicationActivationPolicyAccessory];
        AppDelegate *delegate = [[AppDelegate alloc] init];
        app.delegate = delegate;
        [app run];
    }
    return 0;
}
