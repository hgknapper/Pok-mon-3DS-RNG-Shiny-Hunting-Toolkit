"""Bounded GDB transport: memory reads only; resume the pause caused by selection."""
import socket
import time

class GDB:
    def __init__(self, host='127.0.0.1', port=24689, timeout=3):
        self.s = socket.create_connection((host, port), timeout)
        self.s.settimeout(timeout)
        self.s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.timeout = timeout
        self.chunk_size = 1024
        self.selection_pending = False
    def __enter__(self):
        return self
    def __exit__(self, *args):
        try:
            if self.selection_pending:
                self.resume_selection()
        finally:
            self.s.close()
    def resume_selection(self):
        # Azahar's '?' sets UnscheduleMode::GDB. 'c' has an ACK but no reply.
        # This restores execution; it does not write guest memory/registers.
        self.s.sendall(b'$c#63')
        if self._byte(time.monotonic()+self.timeout) != b'+':
            raise IOError('GDB did not acknowledge resume')
        self.selection_pending = False
    def _byte(self, deadline):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError('RSP packet deadline exceeded')
        self.s.settimeout(remaining)
        value = self.s.recv(1)
        if not value:
            raise ConnectionError('GDB disconnected')
        return value
    def packet(self, command):
        if not (command in ('?', 'qSupported', 'g') or command.startswith('m')):
            raise ValueError('Read-only transport: command prohibited')
        data = command.encode('ascii')
        wire = b'$' + data + b'#' + f'{sum(data)&255:02x}'.encode()
        self.s.sendall(wire)
        deadline = time.monotonic() + self.timeout
        while True:
            c = self._byte(deadline)
            if c == b'-':
                raise IOError('GDB rejected request checksum')
            if c == b'$':
                break
        payload = bytearray()
        while True:
            c = self._byte(deadline)
            if c == b'#':
                break
            payload.extend(c)
            if len(payload) > 65536:
                raise IOError('Oversized RSP packet')
        checksum = self._byte(deadline) + self._byte(deadline)
        if int(checksum, 16) != sum(payload) & 255:
            self.s.sendall(b'-')
            raise IOError('RSP checksum mismatch')
        self.s.sendall(b'+')
        return payload.decode('ascii')
    def select(self):
        features = self.packet('qSupported')
        for feature in features.split(';'):
            if feature.startswith('PacketSize='):
                self.chunk_size = min(4096, max(1, (int(feature.split('=')[1],16)-16)//2))
        self.selection_pending = True
        stop = self.packet('?')
        if not stop.startswith(('T','S')):
            raise IOError(f'Process selection failed: {stop}')
        self.resume_selection()
        return {'features': features, 'selection': stop, 'execution_resumed': True,
                'selection_briefly_pauses_game': True}
    def read(self, address, size):
        if address < 0 or size < 0 or address+size > 2**32 or size > 8*1024*1024:
            raise ValueError('Invalid or excessive memory read')
        output = bytearray()
        while len(output) < size:
            n = min(self.chunk_size, size-len(output))
            response = self.packet(f'm{address+len(output):x},{n:x}')
            if response.startswith('E'):
                raise IOError(f'Memory read 0x{address+len(output):08X}: {response}')
            block = bytes.fromhex(response)
            if len(block) != n:
                raise IOError(f'Short memory response: wanted {n}, got {len(block)}')
            output.extend(block)
        return bytes(output)
