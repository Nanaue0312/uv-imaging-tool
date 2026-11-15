// UVC class control requests on macOS without taking the interface away
// from UVCAssistant.
//
// Since macOS 12.3 the VideoControl interface is exclusively owned by the
// user-space UVCAssistant, so libusb and IOUSBHostInterface (which both need
// exclusive ownership) are refused. The legacy IOUSBLib interface plug-in can
// still issue ControlRequest on the default pipe (pipeRef 0) WITHOUT opening
// the interface; class requests addressed to the interface go through and the
// video stream keeps running. If that fails we fall back to DeviceRequest on
// the parent device, also without opening it.
//
// usage: macos_iohost [-l LOCATION] get|set VID PID INTERFACE UNIT SELECTOR LENGTH [hex]
//   get prints the payload as hex, set prints the transferred byte count.
//   LOCATION (hex locationID) picks one of several identical devices.
#import <Foundation/Foundation.h>
#import <IOKit/IOKitLib.h>
#import <IOKit/IOCFPlugIn.h>
#import <IOKit/usb/IOUSBLib.h>

#define UVC_SET_CUR 0x01
#define UVC_GET_CUR 0x81
#define TIMEOUT_MS 1000

static NSData *decodeHex(const char *s) {
    size_t n = strlen(s);
    if ((n & 1) != 0) return nil;
    NSMutableData *data = [NSMutableData dataWithLength:n / 2];
    unsigned char *out = data.mutableBytes;
    for (size_t i = 0; i < n; i += 2) {
        unsigned int v;
        if (sscanf(s + i, "%2x", &v) != 1) return nil;
        out[i / 2] = (unsigned char)v;
    }
    return data;
}

static uint32_t registryNumber(io_service_t service, CFStringRef key) {
    CFTypeRef value = IORegistryEntryCreateCFProperty(service, key, kCFAllocatorDefault, 0);
    if (!value) return UINT32_MAX;
    uint32_t result = UINT32_MAX;
    if (CFGetTypeID(value) == CFNumberGetTypeID())
        CFNumberGetValue((CFNumberRef)value, kCFNumberSInt32Type, &result);
    CFRelease(value);
    return result;
}

// Find the interface service with the given number whose parent device has
// VID/PID (and locationID, unless it is UINT32_MAX). On success *device holds
// the retained parent device service.
static io_service_t findInterface(uint32_t vid, uint32_t pid, uint32_t location, uint32_t number,
                                  io_service_t *device) {
    *device = IO_OBJECT_NULL;
    io_iterator_t it = IO_OBJECT_NULL;
    if (IOServiceGetMatchingServices(kIOMasterPortDefault, IOServiceMatching("IOUSBHostInterface"), &it)
            != KERN_SUCCESS)
        return IO_OBJECT_NULL;
    io_service_t found = IO_OBJECT_NULL, cand;
    while ((cand = IOIteratorNext(it)) != IO_OBJECT_NULL) {
        io_service_t parent = IO_OBJECT_NULL;
        IORegistryEntryGetParentEntry(cand, kIOServicePlane, &parent);
        uint32_t v = registryNumber(cand, CFSTR("idVendor"));
        uint32_t p = registryNumber(cand, CFSTR("idProduct"));
        if (parent != IO_OBJECT_NULL) {
            if (v == UINT32_MAX) v = registryNumber(parent, CFSTR("idVendor"));
            if (p == UINT32_MAX) p = registryNumber(parent, CFSTR("idProduct"));
        }
        BOOL here = location == UINT32_MAX;
        if (!here) {
            uint32_t l = registryNumber(cand, CFSTR("locationID"));
            if (l == UINT32_MAX && parent != IO_OBJECT_NULL) l = registryNumber(parent, CFSTR("locationID"));
            here = l == location;
        }
        if (v == vid && p == pid && here && registryNumber(cand, CFSTR("bInterfaceNumber")) == number) {
            found = cand;
            *device = parent;
            break;
        }
        if (parent != IO_OBJECT_NULL) IOObjectRelease(parent);
        IOObjectRelease(cand);
    }
    IOObjectRelease(it);
    return found;
}

static IOReturn viaInterface(io_service_t service, IOUSBDevRequestTO *req) {
    IOCFPlugInInterface **plugin = NULL;
    SInt32 score = 0;
    IOReturn kr = IOCreatePlugInInterfaceForService(service, kIOUSBInterfaceUserClientTypeID,
                                                    kIOCFPlugInInterfaceID, &plugin, &score);
    if (kr != kIOReturnSuccess || !plugin) return kr ? kr : kIOReturnError;
    IOUSBInterfaceInterface190 **intf = NULL;
    HRESULT hr = (*plugin)->QueryInterface(plugin, CFUUIDGetUUIDBytes(kIOUSBInterfaceInterfaceID190),
                                           (LPVOID *)&intf);
    IODestroyPlugInInterface(plugin);
    if (hr || !intf) return kIOReturnUnsupported;
    // Deliberately no USBInterfaceOpen(): UVCAssistant owns the interface.
    kr = (*intf)->ControlRequestTO(intf, 0, req);
    (*intf)->Release(intf);
    return kr;
}

static IOReturn viaDevice(io_service_t service, IOUSBDevRequestTO *req) {
    IOCFPlugInInterface **plugin = NULL;
    SInt32 score = 0;
    IOReturn kr = IOCreatePlugInInterfaceForService(service, kIOUSBDeviceUserClientTypeID,
                                                    kIOCFPlugInInterfaceID, &plugin, &score);
    if (kr != kIOReturnSuccess || !plugin) return kr ? kr : kIOReturnError;
    IOUSBDeviceInterface187 **dev = NULL;
    HRESULT hr = (*plugin)->QueryInterface(plugin, CFUUIDGetUUIDBytes(kIOUSBDeviceInterfaceID187),
                                           (LPVOID *)&dev);
    IODestroyPlugInInterface(plugin);
    if (hr || !dev) return kIOReturnUnsupported;
    kr = (*dev)->DeviceRequestTO(dev, req);  // no USBDeviceOpen() either
    (*dev)->Release(dev);
    return kr;
}

int main(int argc, const char **argv) {
    @autoreleasepool {
        unsigned int location = UINT32_MAX;
        if (argc > 2 && strcmp(argv[1], "-l") == 0) {
            if (sscanf(argv[2], "%x", &location) != 1) {
                fprintf(stderr, "invalid location\n");
                return 2;
            }
            argc -= 2;
            argv += 2;
        }
        if (argc < 8) {
            fprintf(stderr, "usage: macos_iohost [-l LOCATION] get|set VID PID INTERFACE UNIT SELECTOR LENGTH [hex]\n");
            return 2;
        }
        BOOL isGet = strcmp(argv[1], "get") == 0, isSet = strcmp(argv[1], "set") == 0;
        unsigned int vid, pid, number, unit, selector, length;
        if ((!isGet && !isSet) ||
            sscanf(argv[2], "%x", &vid) != 1 || sscanf(argv[3], "%x", &pid) != 1 ||
            sscanf(argv[4], "%u", &number) != 1 || sscanf(argv[5], "%u", &unit) != 1 ||
            sscanf(argv[6], "%x", &selector) != 1 || sscanf(argv[7], "%u", &length) != 1) {
            fprintf(stderr, "invalid arguments\n");
            return 2;
        }
        NSMutableData *data;
        if (isSet) {
            data = argc > 8 ? [decodeHex(argv[8]) mutableCopy] : nil;
            if (!data || data.length != length) {
                fprintf(stderr, "invalid hex payload\n");
                return 2;
            }
        } else {
            data = [NSMutableData dataWithLength:length];
        }

        io_service_t device = IO_OBJECT_NULL;
        io_service_t service = findInterface(vid, pid, location, number, &device);
        if (service == IO_OBJECT_NULL) {
            fprintf(stderr, "UVC control interface not found\n");
            return 1;
        }

        IOUSBDevRequestTO req = {0};
        req.bmRequestType = isGet ? 0xA1 : 0x21;  // class, interface, IN/OUT
        req.bRequest = isGet ? UVC_GET_CUR : UVC_SET_CUR;
        req.wValue = (UInt16)(selector << 8);
        req.wIndex = (UInt16)((unit << 8) | number);
        req.wLength = (UInt16)data.length;
        req.pData = data.mutableBytes;
        req.noDataTimeout = TIMEOUT_MS;
        req.completionTimeout = TIMEOUT_MS;

        IOReturn kr = viaInterface(service, &req);
        if (kr != kIOReturnSuccess && device != IO_OBJECT_NULL) {
            IOReturn first = kr;
            req.wLenDone = 0;
            kr = viaDevice(device, &req);
            if (kr != kIOReturnSuccess)
                fprintf(stderr, "interface request: 0x%08x, ", first);
        }
        IOObjectRelease(service);
        if (device != IO_OBJECT_NULL) IOObjectRelease(device);
        if (kr != kIOReturnSuccess) {
            fprintf(stderr, "USB control request failed: 0x%08x\n", kr);
            return 1;
        }
        if (isGet) {
            if (req.wLenDone < length) {
                fprintf(stderr, "short USB response: %u bytes\n", (unsigned)req.wLenDone);
                return 1;
            }
            const unsigned char *p = data.bytes;
            for (NSUInteger i = 0; i < data.length; i++) printf("%02x", p[i]);
            putchar('\n');
        } else {
            printf("%u\n", (unsigned)req.wLenDone);
        }
        return 0;
    }
}
