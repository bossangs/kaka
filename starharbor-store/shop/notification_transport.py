"""SMTP transport pinned to validated public IPs, keeping TLS hostname checks."""
import socket
import time
import smtplib
from .payment_transport import public_addresses


def _public_socket(host,port,timeout,source_address=None):
    deadline=time.monotonic()+float(timeout)
    addresses=public_addresses(host,port)
    for address in addresses[:4]:
        remaining=deadline-time.monotonic()
        if remaining<=0:break
        try:return socket.create_connection((address,port),remaining,source_address)
        except OSError:continue
    raise ConnectionError('restricted SMTP connection failed')


class PublicSMTP(smtplib.SMTP):
    def _get_socket(self,host,port,timeout):
        return _public_socket(host,port,timeout,self.source_address)


class PublicSMTPSSL(smtplib.SMTP_SSL):
    def _get_socket(self,host,port,timeout):
        sock=_public_socket(host,port,timeout,self.source_address)
        try:return self.context.wrap_socket(sock,server_hostname=self._host)
        except Exception:
            sock.close()
            raise
