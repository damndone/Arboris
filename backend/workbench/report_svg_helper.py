"""Build one fixed, process-private AppKit executable for drawing report figures."""
import hashlib
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from threading import Lock

_SOURCE = br"""
#import <AppKit/AppKit.h>
#import <CoreGraphics/CoreGraphics.h>
#import <math.h>

// CoreSVG drops the transform on a <path> referenced by <use>. Matplotlib
// stores glyphs as such paths. Keep their coordinate transform on a child
// of an addressable group in the private rendering copy.
static NSData *drawingBytes(NSData *bytes) {
    NSXMLDocument *document = [[NSXMLDocument alloc] initWithData:bytes
          options:NSXMLNodeLoadExternalEntitiesNever | NSXMLNodePreserveWhitespace error:nil];
    NSString *svg = @"http://www.w3.org/2000/svg";
    NSXMLElement *root = document.rootElement;
    if (![root.localName isEqual:@"svg"] || ![root.URI isEqual:svg]) return nil;
    NSArray *paths = [root nodesForXPath:@"//*[local-name()='defs']/*[local-name()='path' and @id and @transform]" error:nil];
    if (!paths.count) return bytes;
    for (NSXMLElement *path in paths) {
        if (![path.URI isEqual:svg]) continue;
        NSXMLElement *parent = (NSXMLElement *)path.parent;
        NSUInteger position = path.index;
        NSXMLNode *identity = [path attributeForName:@"id"];
        NSXMLElement *group = [NSXMLElement elementWithName:@"g" URI:svg];
        [identity detach];
        [group addAttribute:identity];
        [path detach];
        [group addChild:path];
        [parent insertChild:group atIndex:position];
    }
    return document.XMLData;
}

int main(void) {
    @autoreleasepool {
        NSData *bytes = [NSData dataWithContentsOfFile:@"figure.svg"];
        NSData *drawing = bytes ? drawingBytes(bytes) : nil;
        NSImage *figure = drawing ? [[NSImage alloc] initWithData:drawing] : nil;
        NSSize size = figure.size;
        if (!figure || !isfinite(size.width) || !isfinite(size.height) ||
            size.width <= 0 || size.height <= 0 || size.width > 32768 || size.height > 32768) return 2;
        figure.cacheMode = NSImageCacheNever;
        CGRect page = CGRectMake(0, 0, size.width, size.height);
        NSURL *destination = [NSURL fileURLWithPath:@"figure.pdf"];
        CGContextRef pdf = CGPDFContextCreateWithURL((__bridge CFURLRef)destination, &page, NULL);
        if (!pdf) return 3;
        CGPDFContextBeginPage(pdf, NULL);
        [NSGraphicsContext saveGraphicsState];
        [NSGraphicsContext setCurrentContext:[NSGraphicsContext graphicsContextWithCGContext:pdf flipped:NO]];
        [figure drawInRect:page];
        [NSGraphicsContext restoreGraphicsState];
        CGPDFContextEndPage(pdf);
        CGPDFContextClose(pdf);
        CGContextRelease(pdf);
    }
    return 0;
}
"""

_lock = Lock()
_cached = None


def appkit_helper() -> Path:
    """Only execute a file this worker compiled from the in-package source."""
    global _cached
    with _lock:
        if _cached is not None:
            cache, digest = _cached
            binary = Path(cache.name).resolve() / "draw"
            if binary.is_symlink() or hashlib.sha256(binary.read_bytes()).digest() != digest:
                raise ValueError("The private AppKit helper changed after compilation.")
            return binary
        roots = [(Path("/Library/Developer/CommandLineTools/usr/bin/clang"),
                  Path("/Library/Developer/CommandLineTools/SDKs/MacOSX.sdk")),
                 (Path("/Applications/Xcode.app/Contents/Developer/Toolchains/XcodeDefault.xctoolchain/usr/bin/clang"),
                  Path("/Applications/Xcode.app/Contents/Developer/Platforms/MacOSX.platform/Developer/SDKs/MacOSX.sdk"))]
        tools = next(((clang, sdk) for clang, sdk in roots if clang.is_file() and sdk.is_dir()), None)
        if tools is None:
            raise ValueError("Install Apple Command Line Tools to preview registered SVG figures.")
        clang, sdk = tools
        cache = TemporaryDirectory(prefix="wb-appkit-helper-")
        binary = Path(cache.name).resolve() / "draw"
        try:
            with TemporaryDirectory(prefix="wb-appkit-build-") as scratch:
                result = subprocess.run([str(clang), "-isysroot", str(sdk), "-fobjc-arc", "-x", "objective-c",
                                         "-", "-framework", "AppKit", "-framework", "CoreGraphics", "-o", str(binary)],
                                        input=_SOURCE, capture_output=True, cwd=scratch, timeout=45,
                                        env={"HOME": scratch, "TMPDIR": scratch, "PATH": "/usr/bin:/bin"})
            if result.returncode:
                raise ValueError("The Apple toolchain could not build the local SVG renderer.")
            os.chmod(binary, 0o500)
            _cached = cache, hashlib.sha256(binary.read_bytes()).digest()
            return binary
        except BaseException:
            cache.cleanup()
            raise
