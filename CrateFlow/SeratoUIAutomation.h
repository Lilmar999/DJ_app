#import <Cocoa/Cocoa.h>
#import <CoreGraphics/CoreGraphics.h>

NS_ASSUME_NONNULL_BEGIN

NSString *V2SeratoLibraryDatabasePath(void);
NSString *V2SeratoDataDirectory(void);

@interface SeratoUIAutomation : NSObject

+ (BOOL)hasAccessibilityPermission;
+ (BOOL)requestAccessibilityPermission;
+ (BOOL)hasScreenCapturePermission;
+ (BOOL)requestScreenCapturePermission;

+ (BOOL)isSeratoRunning;
+ (BOOL)isSeratoFrontmost;
+ (NSDictionary<NSString *, NSNumber *> *)sampleLiveDeckStateWithError:
    (NSString * _Nullable * _Nullable)error;
+ (NSDictionary<NSString *, NSNumber *> *)sampleLiveDeckStateForDeckMask:
        (NSUInteger)deckMask
                                                       error:
    (NSString * _Nullable * _Nullable)error;
+ (BOOL)ensureSeratoReadyWithTimeout:(NSTimeInterval)timeout
                               error:(NSString * _Nullable * _Nullable)error;
+ (void)activateSerato;
+ (void)dismissSeratoMenus;

+ (BOOL)findCratePoint:(NSString *)crateName
            parentName:(nullable NSString *)parentName
        parentExpanded:(BOOL)parentExpanded
                  point:(CGPoint *)outPoint
                  error:(NSString * _Nullable * _Nullable)error;

+ (BOOL)dragFiles:(NSArray<NSString *> *)filePaths
      toCrateName:(NSString *)crateName
       parentName:(nullable NSString *)parentName
   parentExpanded:(BOOL)parentExpanded
            error:(NSString * _Nullable * _Nullable)error;

+ (BOOL)dragSeratoTracks:(NSArray<NSString *> *)searchTerms
             toCrateName:(NSString *)crateName
              parentName:(nullable NSString *)parentName
          parentExpanded:(BOOL)parentExpanded
                   error:(NSString * _Nullable * _Nullable)error;

+ (BOOL)loadTrackWithSearchTerm:(NSString *)searchTerm
                         toDeck:(NSInteger)deck
                          error:(NSString * _Nullable * _Nullable)error;
+ (BOOL)loadTrackFromFilePath:(NSString *)filePath
                       toDeck:(NSInteger)deck
                        error:(NSString * _Nullable * _Nullable)error;

+ (BOOL)clickAnalyzeFilesWithError:(NSString * _Nullable * _Nullable)error;
+ (BOOL)triggerRescanFileInfoWithError:(NSString * _Nullable * _Nullable)error;
+ (BOOL)selectCrateNamed:(NSString *)crateName
              parentName:(nullable NSString *)parentName
          parentExpanded:(BOOL)parentExpanded
                   error:(NSString * _Nullable * _Nullable)error;
+ (BOOL)ensureAllLibraryViewWithError:(NSString * _Nullable * _Nullable)error;

@end

NS_ASSUME_NONNULL_END
