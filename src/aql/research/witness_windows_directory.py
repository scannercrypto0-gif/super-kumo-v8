"""Windows directory-handle backend for the offline witness store."""

from contextlib import ExitStack, contextmanager
import ctypes as C
from ctypes import wintypes as W
import os
import re
import struct

from aql.warehouse.storage import need

SYNCHRONIZE = 0x100000
READ_ATTRIBUTES = 0x80
READ_DATA = 1
WRITE_DATA = 2
SHARE_READ_WRITE = 3
SHARE_READ_WRITE_DELETE = 7
DIRECTORY = 0x10
REPARSE_POINT = 0x400
OPEN_REPARSE_POINT = 0x00200000
SYNCHRONOUS_NONALERT = 0x20
DIRECTORY_FILE = 1
NON_DIRECTORY_FILE = 0x40
FILE_OPEN = 1
FILE_CREATE = 2
OBJ_CASE_INSENSITIVE = 0x40
OBJ_DONT_REPARSE = 0x1000
NO_MORE_FILES = 0x80000006


class _UnicodeString(C.Structure):
    _fields_ = [('length', W.USHORT), ('maximum_length', W.USHORT), ('buffer', W.LPWSTR)]


class _ObjectAttributes(C.Structure):
    _fields_ = [
        ('length', W.ULONG), ('root', W.HANDLE), ('name', C.POINTER(_UnicodeString)),
        ('attributes', W.ULONG), ('security', C.c_void_p), ('quality', C.c_void_p),
    ]


class _IoStatus(C.Structure):
    _fields_ = [('status_or_pointer', C.c_void_p), ('information', C.c_size_t)]


class _FileInformation(C.Structure):
    _fields_ = [
        ('attributes', W.DWORD), ('creation', W.FILETIME), ('accessed', W.FILETIME),
        ('written', W.FILETIME), ('volume', W.DWORD), ('size_high', W.DWORD),
        ('size_low', W.DWORD), ('links', W.DWORD), ('index_high', W.DWORD), ('index_low', W.DWORD),
    ]


def _function(library, name, result, *arguments):
    function = getattr(library, name)
    function.restype = result
    function.argtypes = arguments
    return function


class _WindowsAPI:
    def __init__(self):
        kernel = C.WinDLL('kernel32', use_last_error=True)
        native = C.WinDLL('ntdll')
        self._open_root = _function(kernel, 'CreateFileW', W.HANDLE, W.LPCWSTR, W.DWORD, W.DWORD,
                                    C.c_void_p, W.DWORD, W.DWORD, W.HANDLE)
        self._close = _function(kernel, 'CloseHandle', W.BOOL, W.HANDLE)
        self._info = _function(kernel, 'GetFileInformationByHandle', W.BOOL, W.HANDLE,
                               C.POINTER(_FileInformation))
        self._open_relative = _function(
            native, 'NtCreateFile', C.c_long, C.POINTER(W.HANDLE), W.ULONG,
            C.POINTER(_ObjectAttributes), C.POINTER(_IoStatus), C.c_void_p,
            W.ULONG, W.ULONG, W.ULONG, W.ULONG, C.c_void_p, W.ULONG)
        self._query = _function(
            native, 'NtQueryDirectoryFile', C.c_long, W.HANDLE, W.HANDLE, C.c_void_p, C.c_void_p,
            C.POINTER(_IoStatus), C.c_void_p, W.ULONG, W.ULONG, C.c_ubyte, C.c_void_p, C.c_ubyte)
        self._to_win32 = _function(native, 'RtlNtStatusToDosError', W.ULONG, C.c_long)

    def close(self, handle):
        self._close(handle)

    def _check_status(self, status):
        if status < 0:
            code = self._to_win32(status)
            if code in (80, 183):
                raise FileExistsError('WITNESS_OBJECT_EXISTS')
            if code in (2, 3):
                raise FileNotFoundError('WITNESS_OBJECT_MISSING')
            raise C.WinError(code)

    def open_root(self, anchor):
        need(re.fullmatch(r'[A-Za-z]:\\', anchor) is not None, 'WITNESS_WINDOWS_VOLUME')
        handle = self._open_root(anchor, READ_DATA | READ_ATTRIBUTES | SYNCHRONIZE,
                                 SHARE_READ_WRITE, None, 3,
                                 0x02000000 | OPEN_REPARSE_POINT, None)
        if handle in (None, C.c_void_p(-1).value):
            raise C.WinError(C.get_last_error())
        return handle

    def open_relative(self, parent, name, *, directory=False, create=False):
        need(name not in ('', '.', '..') and not any(char in name for char in '\\/:\0'),
             'WITNESS_WINDOWS_COMPONENT')
        length = len(name.encode('utf-16-le'))
        need(length <= 510, 'WITNESS_WINDOWS_COMPONENT')
        buffer = C.create_unicode_buffer(name)
        string = _UnicodeString(length, length + 2, C.cast(buffer, W.LPWSTR))
        attributes = _ObjectAttributes(C.sizeof(_ObjectAttributes), parent, C.pointer(string),
                                       OBJ_CASE_INSENSITIVE | OBJ_DONT_REPARSE, None, None)
        result, io = W.HANDLE(), _IoStatus()
        access = READ_ATTRIBUTES | SYNCHRONIZE | (WRITE_DATA if create else READ_DATA)
        options = SYNCHRONOUS_NONALERT | OPEN_REPARSE_POINT
        options |= DIRECTORY_FILE if directory else NON_DIRECTORY_FILE
        self._check_status(self._open_relative(
            C.byref(result), access, C.byref(attributes), C.byref(io), None, 0,
            SHARE_READ_WRITE if directory else SHARE_READ_WRITE_DELETE,
            FILE_CREATE if create else FILE_OPEN, options, None, 0))
        return result.value

    def information(self, handle):
        info = _FileInformation()
        if not self._info(handle, C.byref(info)):
            raise C.WinError(C.get_last_error())
        identity = (info.volume, (info.index_high << 32) | info.index_low)
        return identity, info.attributes, info.links, (info.size_high << 32) | info.size_low

    def into_fd(self, handle, *, create):
        import msvcrt

        return msvcrt.open_osfhandle(handle, os.O_BINARY | (os.O_WRONLY if create else os.O_RDONLY))

    def names(self, handle):
        result, buffer, first = set(), C.create_string_buffer(65536), True
        while True:
            io = _IoStatus()
            # FileNamesInformation is a chain of 12-byte headers and UTF-16 names.
            status = self._query(handle, None, None, None, C.byref(io), buffer, len(buffer),
                                 12, False, None, first)
            first = False
            if status & 0xFFFFFFFF == NO_MORE_FILES:
                return result
            self._check_status(status)
            raw = buffer.raw[:io.information]
            offset = 0
            while True:
                need(offset + 12 <= len(raw), 'WITNESS_WINDOWS_INVENTORY')
                link, _, width = struct.unpack_from('<III', raw, offset)
                end = offset + 12 + width
                need(width % 2 == 0 and end <= len(raw), 'WITNESS_WINDOWS_INVENTORY')
                name = raw[offset + 12:end].decode('utf-16-le')
                if name not in ('.', '..'):
                    result.add(name)
                if not link:
                    break
                need(link >= 12 + width, 'WITNESS_WINDOWS_INVENTORY')
                offset += link


class WindowsPinnedDirectory:
    def __init__(self, root, max_object, *, api=None):
        self.root = root
        self.max_object = max_object
        self.api = _WindowsAPI() if api is None else api
        with self._open_chain() as (_, identities):
            self.identities = identities
        self.verify()

    @contextmanager
    def _open_chain(self):
        api = self.api
        handles = []
        try:
            handles.append(api.open_root(self.root.anchor))
            identities = []
            for component in (*self.root.parts[1:], None):
                identity, attributes, _, _ = api.information(handles[-1])
                need(attributes & DIRECTORY and not attributes & REPARSE_POINT,
                     'WITNESS_WINDOWS_REPARSE_OR_NOT_DIRECTORY')
                identities.append(identity)
                if component is not None:
                    handles.append(api.open_relative(handles[-1], component, directory=True))
            yield handles[-1], identities
        finally:
            for handle in reversed(handles):
                api.close(handle)

    @contextmanager
    def protected(self):
        # Each directory denies delete sharing until the operation finishes.
        # Acquire the entire chain before yielding a handle for relative I/O.
        with ExitStack() as cleanup:
            try:
                handle, identities = cleanup.enter_context(self._open_chain())
            except OSError as error:
                raise ValueError('WITNESS_DIRECTORY_CHANGED') from error
            need(identities == self.identities, 'WITNESS_DIRECTORY_CHANGED')
            yield handle

    def verify(self):
        with self.protected():
            pass

    @contextmanager
    def _file(self, name, *, create=False):
        with self.protected() as directory:
            handle = self.api.open_relative(directory, name, create=create)
            try:
                _, attributes, links, size = self.api.information(handle)
                need(not attributes & (DIRECTORY | REPARSE_POINT) and links == 1,
                     'WITNESS_OBJECT_SCOPE')
                self.verify()
                fd = self.api.into_fd(handle, create=create)
                handle = None  # Ownership moved to the CRT descriptor.
                with os.fdopen(fd, 'wb' if create else 'rb') as stream:
                    yield stream, size
            finally:
                if handle is not None:
                    self.api.close(handle)
            self.verify()

    def read(self, name):
        with self._file(name) as (stream, size):
            need(0 < size <= self.max_object, 'WITNESS_OBJECT_SCOPE')
            raw = stream.read(self.max_object + 1)
        need(len(raw) == size, 'WITNESS_OBJECT_SCOPE')
        return raw

    def create(self, name, raw):
        with self.protected():
            with self._file(name, create=True) as (stream, _):
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            need(self.read(name) == raw, 'WITNESS_READBACK')

    def files(self):
        with self.protected() as directory:
            names = self.api.names(directory)
            self.verify()
            return names
