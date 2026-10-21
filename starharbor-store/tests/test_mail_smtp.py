"""Loopback-only SMTP protocol integration; no external email or credentials."""
import socketserver
import threading
from email import policy
from email.parser import BytesParser
from test_core import app, client, order, seeded, csrf, admin
from shop import mailer, notifications


def test_auto_manual_delivery_through_local_smtp_protocol(client, app, monkeypatch):
    messages=[]
    class Handler(socketserver.StreamRequestHandler):
        def send(self,value):self.wfile.write(value.encode());self.wfile.flush()
        def handle(self):
            self.send('220 local.test ESMTP test only\r\n')
            while True:
                line=self.rfile.readline(10000)
                if not line:return
                command=line.decode('ascii','replace').strip().upper()
                if command.startswith(('EHLO','HELO')):self.send('250-local.test\r\n250 8BITMIME\r\n')
                elif command.startswith('MAIL FROM:'):self.send('250 ok\r\n')
                elif command.startswith('RCPT TO:'):
                    self.send('250 ok\r\n' if '@EXAMPLE.TEST>' in command else '550 test recipients only\r\n')
                elif command=='DATA':
                    self.send('354 End with dot\r\n');chunks=[]
                    while True:
                        data=self.rfile.readline(200000)
                        if data in (b'.\r\n',b''):break
                        chunks.append(data[1:] if data.startswith(b'..') else data)
                    messages.append(BytesParser(policy=policy.default).parsebytes(b''.join(chunks)))
                    self.send('250 local-accepted\r\n')
                elif command=='QUIT':self.send('221 bye\r\n');return
                elif command=='RSET':self.send('250 ok\r\n')
                else:self.send('500 unknown\r\n')
    with socketserver.ThreadingTCPServer(('127.0.0.1',0),Handler) as server:
        server.daemon_threads=True
        worker=threading.Thread(target=server.serve_forever,daemon=True);worker.start()
        try:
            token=admin(client)
            from test_notification_end_to_end import MAIL
            values=dict(MAIL);values.update(MAIL_OWNER_NEW_ORDER='false',MAIL_BUYER_PAID='false')
            assert client.put('/api/admin/notification-settings/mail',json={'enabled':True,'values':values},headers={'X-CSRF-Token':token}).status_code==200
            def isolated_loopback_sender(cfg,message):
                assert cfg['restricted'] and cfg['security']=='starttls'
                # Test-only sink transport: no external routing and no credentials.
                local=dict(cfg,host='127.0.0.1',port=server.server_address[1],security='plain',username='',password='',restricted=False)
                mailer._smtp_send(local,message)
            monkeypatch.setattr(notifications,'_smtp_send',isolated_loopback_sender)
            auto,at=order(client,seeded(client,'星屿体验通行证')['id'])
            r=client.post('/api/orders/'+auto['order_no']+'/checkout',json={'provider':'free'},headers={'X-Order-Token':at,'X-CSRF-Token':csrf(client)})
            assert r.json['order']['status']=='fulfilled'
            manual,mt=order(client,seeded(client,'站点启航咨询')['id'])
            r=client.post('/api/orders/'+manual['order_no']+'/checkout',json={'provider':'free'},headers={'X-Order-Token':mt,'X-CSRF-Token':csrf(client)})
            assert r.json['order']['status']=='paid'
            token=admin(client)
            assert client.post('/api/admin/orders/'+manual['order_no']+'/fulfill',json={'content':'SMTP-PRIVATE-MANUAL-CARD'},headers={'X-CSRF-Token':token}).status_code==200
            result=notifications.process_batch(app)
            assert result['sent']==2 and len(messages)==2
            assert all(str(m['To'])=='buyer@example.test' for m in messages)
            assert any(auto['order_no'] in m.get_content() for m in messages)
            assert any(manual['order_no'] in m.get_content() for m in messages)
            assert all('SMTP-PRIVATE-MANUAL-CARD' not in m.get_content() and 'BuyerLookup9Strong' not in m.get_content() and '/#lookup' in m.get_content() for m in messages)
            assert len({str(m['Message-ID']) for m in messages})==2
            assert notifications.process_batch(app)['claimed']==0
        finally:server.shutdown();worker.join(3)
