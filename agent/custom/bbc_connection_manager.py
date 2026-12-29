"""
BBC 连接管理器 - 管理 BBC TCP 连接、回调监听、进程启动和模拟器连接
只管理本 Agent 启动的 BBC 子进程
"""
import json
import os
import socket
import struct
import subprocess
import threading
import time
import logging
import psutil
from typing import Optional
import mfaalog

logger = logging.getLogger("BbcConnectionManager")

# BBC TCP 配置
BBC_TCP_HOST = "127.0.0.1"
BBC_TCP_PORT = 25001
BBC_CALLBACK_PORT = 25002

# BBC 路径配置
AGENT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BBC_PATH = os.path.join(AGENT_ROOT, '..', 'BBchannel')
BBC_EXE_PATH = os.path.join(BBC_PATH, 'dist', 'BBchannel64', 'BBchannel.exe')
BBC_EXE_PATH = os.path.abspath(BBC_EXE_PATH)


class BbcConnectionManager:
    """BBC 连接管理器 - 每个 Agent 进程共用一个实例"""
    
    def __init__(self):
        self._tcp_sock: Optional[socket.socket] = None  # TCP 命令通道 socket
        self._callback_server: Optional[socket.socket] = None  # 回调监听服务器 socket
        self._callback_thread: Optional[threading.Thread] = None  # 回调监听线程
        self._message_queue = []  # 消息队列：缓存所有回调消息
        self._queue_lock = threading.Lock()  # 消息队列锁
        self._popup_callback = None  # 弹窗回调函数
        self._bbc_ready_event = threading.Event()  # BBC TCP服务已启动
        self._bbc_ui_ready_event = threading.Event()  # BBC UI初始化完成（免责声明已关闭）
        self._state = {
            'connected': False,  # TCP 连接状态
            'callback_listening': False,  # 回调监听状态
            'bbc_process': None,  # BBC 进程对象
        }
        self._state_lock = threading.Lock()  # 状态锁
        self._lifecycle_lock = threading.Lock()
        self._closing = threading.Event()
        self._cmd_lock = threading.Lock()  # 命令锁：串行化TCP命令发送-接收事务，防止多线程交叉
        
        mfaalog.info(f"[BbcConnectionManager] 创建新实例, ID: {id(self)}, Event ID: {id(self._bbc_ready_event)}")
        
        # 自动启动回调监听（后台线程持续监听端口 25002）
        self._start_permanent_listener()
    
    @staticmethod
    def _bind_local(sock, port):
        # Windows 的 SO_REUSEADDR 允许抢占其他实例正在监听的地址。
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        sock.bind((BBC_TCP_HOST, port))

    def _start_permanent_listener(self):
        """启动永久回调监听（后台线程）"""
        server_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            self._bind_local(server_sock, BBC_CALLBACK_PORT)
            server_sock.listen(5)
            server_sock.settimeout(2)
            
            with self._state_lock:
                self._callback_server = server_sock
                self._state['callback_listening'] = True
            
            self._callback_thread = threading.Thread(
                target=self._permanent_callback_loop,
                args=(server_sock,),
                daemon=True
            )
            self._callback_thread.start()
            
            mfaalog.info(f"[BbcConnectionManager] 永久回调监听已启动 on port {BBC_CALLBACK_PORT}")
        except Exception as e:
            server_sock.close()
            raise RuntimeError(f"BBC 回调端口 {BBC_CALLBACK_PORT} 无法监听，请检查其他实例") from e
    
    def _permanent_callback_loop(self, server_sock: socket.socket):
        """永久回调监听主循环 - 将消息放入队列"""
        mfaalog.info("[BbcConnectionManager] 永久回调监听循环开始")
        
        while True:
            with self._state_lock:
                if not self._state['callback_listening']:
                    break
            
            try:
                client_sock, addr = server_sock.accept()
                client_sock.settimeout(5)
                
                # 接收消息
                length_bytes = self._recv_all(client_sock, 4)
                if not length_bytes:
                    client_sock.close()
                    continue
                
                length = struct.unpack('>I', length_bytes)[0]
                data = self._recv_all(client_sock, length)
                if not data:
                    client_sock.close()
                    continue
                
                msg = json.loads(data.decode('utf-8'))
                
                # 根据事件类型输出日志
                event = msg.get('event')
                if event == 'popup_show':
                    mfaalog.info(f"[BbcConnectionManager] 收到弹窗: {msg.get('popup_title', '')}")
                elif event == 'popup_closed':
                    mfaalog.debug(f"[BbcConnectionManager] 弹窗已关闭: {msg.get('popup_title', '')}")
                else:
                    mfaalog.debug(f"[BbcConnectionManager] 收到回调: {msg}")
                
                # server_started 只代表 TCP 服务可用；disclaimer_closed 才代表 UI 可以安全操作。
                if event in ['server_started', 'disclaimer_closed']:
                    mfaalog.info(f"[BbcConnectionManager] BBC就绪信号: {event}, Event对象ID: {id(self._bbc_ready_event)}, Event状态: {self._bbc_ready_event.is_set()}")
                    self._bbc_ready_event.set()
                    mfaalog.info(f"[BbcConnectionManager] 已触发事件, Event状态: {self._bbc_ready_event.is_set()}")
                    if event == 'disclaimer_closed':
                        self._bbc_ui_ready_event.set()
                        mfaalog.info("[BbcConnectionManager] BBC UI 初始化完成")
                
                # 放入消息队列
                with self._queue_lock:
                    self._message_queue.append(msg)
                
                # 触发弹窗回调（如果是弹窗事件）
                if msg.get('event') == 'popup_show':
                    mfaalog.info(f"[BbcConnectionManager] 准备触发回调, callback_exists={self._popup_callback is not None}")
                    if self._popup_callback:
                        try:
                            mfaalog.info("[BbcConnectionManager] 开始执行弹窗回调")
                            self._popup_callback(msg)
                            mfaalog.info("[BbcConnectionManager] 弹窗回调执行完成")
                        except Exception as e:
                            import traceback
                            mfaalog.error(f"[BbcConnectionManager] 弹窗回调执行失败: {e}")
                            mfaalog.error(traceback.format_exc())
                    else:
                        mfaalog.warning("[BbcConnectionManager] 弹窗回调未设置")
                
                client_sock.close()
            except socket.timeout:
                continue
            except Exception as e:
                with self._state_lock:
                    if not self._state['callback_listening']:
                        break
                mfaalog.warning(f"[BbcConnectionManager] 回调接收异常: {e}")
                continue
        
        mfaalog.info("[BbcConnectionManager] 永久回调监听循环结束")
    
    def get_message(self, timeout: float = 1.0) -> Optional[dict]:
        """从消息队列获取一条消息（阻塞等待）"""
        start_time = time.time()
        while time.time() - start_time < timeout:
            with self._queue_lock:
                if self._message_queue:
                    return self._message_queue.pop(0)
            time.sleep(0.1)  # 缩短为0.1秒，提高响应速度
        return None
    
    def get_messages_by_title(self, title_keyword: str, timeout: float = 2.0) -> list:
        """获取包含指定关键词的消息列表"""
        messages = []
        start_time = time.time()
        
        while time.time() - start_time < timeout:
            with self._queue_lock:
                for msg in self._message_queue[:]:
                    popup_title = msg.get('popup_title', '')
                    if title_keyword in popup_title:
                        messages.append(msg)
                        self._message_queue.remove(msg)
            
            if messages:
                break
            time.sleep(0.1)  # 缩短为0.1秒，提高响应速度
        
        return messages
    
    def set_popup_callback(self, callback):
        """设置弹窗回调函数"""
        self._popup_callback = callback
        mfaalog.info("[BbcConnectionManager] 弹窗回调已设置")
    
    def connect_tcp(self, timeout: int = 10) -> bool:
        """建立 TCP 连接"""
        with self._state_lock:
            if self._state['connected'] and self._tcp_sock:
                sock = self._tcp_sock
            else:
                sock = None

        if sock is not None:
            # 测试连接是否仍然有效（与命令事务串行化，避免与 send_command 交叉）
            with self._cmd_lock:
                try:
                    sock.settimeout(1)
                    sock.send(b'\x00\x00\x00\x00')  # 空消息测试
                    return True
                except:
                    with self._state_lock:
                        self._disconnect_tcp()
        
        if self.find_bbc_process() is None:
            return False
        sock = None
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(timeout)
            sock.connect((BBC_TCP_HOST, BBC_TCP_PORT))
            self._check_peer(sock)
            
            with self._state_lock:
                self._tcp_sock = sock
                self._state['connected'] = True
            
            mfaalog.info(f"[BbcConnectionManager] TCP 连接成功 {BBC_TCP_HOST}:{BBC_TCP_PORT}")
            return True
        except Exception as e:
            if sock is not None:
                sock.close()
            mfaalog.error(f"[BbcConnectionManager] TCP 连接失败: {e}")
            return False
    
    def disconnect_tcp(self):
        """断开 TCP 连接"""
        with self._state_lock:
            self._disconnect_tcp()
    
    def _disconnect_tcp(self):
        """内部断开方法（需持有锁）"""
        if self._tcp_sock:
            try:
                self._tcp_sock.close()
            except:
                pass
            self._tcp_sock = None
            self._state['connected'] = False
    
    def send_command(self, cmd: str, args: dict = None, timeout: int = 10) -> dict:
        """发送命令并等待响应"""
        with self._state_lock:
            if not self._tcp_sock or not self._state['connected']:
                return {'success': False, 'error': 'Not connected'}
            sock = self._tcp_sock
        
        data = {'cmd': cmd, 'args': args or {}}
        # 命令锁：串行化整个发送-接收事务，防止心跳/弹窗回调等线程同时操作同一 socket 导致请求响应交叉
        with self._cmd_lock:
            original_timeout = None
            try:
                msg = json.dumps(data, ensure_ascii=False).encode('utf-8')
                msg_with_len = len(msg).to_bytes(4, 'big') + msg
                sock.sendall(msg_with_len)
                
                # 接收响应
                original_timeout = sock.gettimeout()
                sock.settimeout(timeout)
                
                length_bytes = self._recv_all(sock, 4)
                if not length_bytes:
                    return {'success': False, 'error': 'Connection closed'}
                
                length = struct.unpack('>I', length_bytes)[0]
                response_data = self._recv_all(sock, length)
                if not response_data:
                    return {'success': False, 'error': 'No response data'}
                
                return json.loads(response_data.decode('utf-8'))
            except socket.timeout:
                return {'success': False, 'error': f'Timeout (cmd={cmd})'}
            except Exception as e:
                mfaalog.error(f"[BbcConnectionManager] 发送命令失败: {e}")
                return {'success': False, 'error': str(e)}
            finally:
                # 无论成功或异常，都恢复原始超时时间，避免影响后续调用
                if original_timeout is not None:
                    try:
                        sock.settimeout(original_timeout)
                    except OSError:
                        pass  # socket 可能已断开/关闭，忽略恢复失败
    
    def _recv_all(self, sock: socket.socket, n: int) -> bytes:
        """接收指定字节数"""
        data = b''
        while len(data) < n:
            try:
                packet = sock.recv(n - len(data))
                if not packet:
                    return None
                data += packet
            except:
                return None
        return data
    
    def is_connected(self) -> bool:
        """检查TCP连接是否有效"""
        with self._state_lock:
            if not self._tcp_sock or not self._state['connected']:
                return False
            sock = self._tcp_sock

        # 命令锁：与 send_command 串行化，避免连接测试与命令发送交叉
        with self._cmd_lock:
            # 测试连接是否仍然可用
            try:
                original_timeout = sock.gettimeout()
                sock.settimeout(1)
                test_msg = json.dumps({'cmd': 'get_status', 'args': {}}).encode('utf-8')
                msg_with_len = len(test_msg).to_bytes(4, 'big') + test_msg
                sock.sendall(msg_with_len)

                length_bytes = self._recv_all(sock, 4)
                if not length_bytes:
                    return False

                length = struct.unpack('>I', length_bytes)[0]
                response_data = self._recv_all(sock, length)
                if not response_data:
                    return False

                sock.settimeout(original_timeout)
                return True
            except:
                with self._state_lock:
                    self._disconnect_tcp()
                return False
    
    def ensure_connected(self, timeout: int = 5) -> bool:
        """确保连接有效，无效则重连"""
        if self.is_connected():
            mfaalog.debug("[BbcConnectionManager] 连接有效")
            return True
        
        mfaalog.info("[BbcConnectionManager] 连接失效，尝试重连...")
        return self.connect_tcp(timeout=timeout)
    
    def clear_message_queue(self):
        """清空消息队列"""
        with self._queue_lock:
            self._message_queue.clear()
        mfaalog.debug("[BbcConnectionManager] 消息队列已清空")
    
    # ==================== BBC 进程管理 ====================
    
    def find_bbc_process(self):
        """只认本实例保存的子进程句柄，不按进程名接管其他安装。"""
        with self._state_lock:
            child = self._state['bbc_process']
        return child if child is not None and child.poll() is None else None

    def _check_peer(self, sock):
        child = self.find_bbc_process()
        address = (BBC_TCP_HOST, BBC_TCP_PORT)
        if child is None or sock.getpeername() != address:
            raise ValueError("BBC 命令连接归属不明")
        owner = psutil.Process(child.pid)
        if not os.path.samefile(owner.exe(), BBC_EXE_PATH):
            raise ValueError("BBC 进程不属于当前安装")
        # 检查实际建立的连接，避免端口探测与连接之间被其他进程抢占。
        peer = sock.getsockname()
        connections = owner.net_connections(kind="tcp4")
        if not any(c.status == psutil.CONN_ESTABLISHED and c.laddr == address and c.raddr == peer
                   for c in connections) or child.poll() is not None:
            raise ValueError("BBC 命令端口不属于当前实例")

    def _kill_bbc_process(self, proc=None):
        with self._state_lock:
            child = self._state['bbc_process']
            if proc is not None and proc is not child:
                return False
            self._disconnect_tcp()
        try:
            if child is not None and child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait(timeout=3)
            with self._state_lock:
                if self._state['bbc_process'] is child:
                    self._state['bbc_process'] = None
            return True
        except Exception as exc:
            mfaalog.warning(f"[BbcConnectionManager] 终止本实例 BBC 失败: {exc}")
            return False

    def shutdown(self):
        self._closing.set()
        with self._lifecycle_lock:
            try:
                return self._kill_bbc_process()
            finally:
                with self._state_lock:
                    self._state['callback_listening'] = False
                    self._callback_server.close()

    def _launch_bbc(self):
        """启动BBC进程"""
        if not os.path.exists(BBC_EXE_PATH):
            mfaalog.error(f"[BbcConnectionManager] BBC可执行文件不存在: {BBC_EXE_PATH}")
            return None
        
        bbc_dir = os.path.dirname(BBC_EXE_PATH)
        _is_debug = BBC_EXE_PATH.endswith('_debug.exe')
        _creation_flags = subprocess.CREATE_NEW_CONSOLE if _is_debug else 0
        
        mfaalog.info(f"[BbcConnectionManager] 启动BBC: {BBC_EXE_PATH}")
        mfaalog.info(f"[BbcConnectionManager] 调试模式: {_is_debug}, 工作目录: {bbc_dir}")
        
        try:
            # 重定向输出到文件
            stdout_file = open(os.path.join(bbc_dir, 'bbc_stdout.log'), 'w', encoding='utf-8')
            stderr_file = open(os.path.join(bbc_dir, 'bbc_stderr.log'), 'w', encoding='utf-8')
            
            proc = subprocess.Popen(
                [BBC_EXE_PATH],
                cwd=bbc_dir,
                creationflags=_creation_flags,
                stdout=stdout_file,
                stderr=stderr_file
            )
            mfaalog.info(f"[BbcConnectionManager] BBC进程已启动，PID: {proc.pid}")
            
            with self._state_lock:
                self._state['bbc_process'] = proc
            
            return proc
        except Exception as e:
            mfaalog.error(f"[BbcConnectionManager] 启动BBC失败: {e}")
            return None
    
    def _wait_for_bbc_ready(self, timeout: int = 30) -> bool:
        """等待 BBC 就绪信号"""
        mfaalog.info(f"[BbcConnectionManager] 等待BBC就绪 (超时{timeout}s)...")
        ready = self._bbc_ready_event.wait(timeout=timeout)
        
        if ready:
            mfaalog.info("[BbcConnectionManager] BBC 就绪事件已触发")
            return True
        else:
            mfaalog.warning(f"[BbcConnectionManager] 等待 BBC 就绪超时 ({timeout}s)")
            return False

    def _wait_for_bbc_ui_ready(self, timeout: int = 15) -> bool:
        """等待 BBC UI 完成初始化，避免在免责声明弹窗仍存在时调用 page.reset。"""
        mfaalog.info(f"[BbcConnectionManager] 等待 BBC UI 初始化完成 (超时{timeout}s)...")
        ready = self._bbc_ui_ready_event.wait(timeout=timeout)
        if ready:
            mfaalog.info("[BbcConnectionManager] BBC UI 已初始化完成")
            return True

        # 某些 BBC 配置可能不会弹免责声明，此时不能无限阻塞；交给后续连接检查兜底。
        mfaalog.warning("[BbcConnectionManager] 等待免责声明关闭超时，将继续进行连接检查")
        return False
    
    # ==================== 模拟器连接 ====================
    
    def connect_emulator(self, connect_cmd: str, connect_args: dict, timeout: int = 30) -> bool:
        """连接模拟器（封装 BBC 命令）"""
        try:
            # auto模式不发送连接命令，直接等待
            if connect_args.get('mode') == 'auto':
                mfaalog.info("[BbcConnectionManager] Auto模式，等待BBC UI初始化...")
                connect_deadline = time.monotonic() + timeout
                ui_wait_timeout = min(15, max(1, timeout))
                self._wait_for_bbc_ui_ready(timeout=ui_wait_timeout)

                # 不再使用固定5秒等待，轮询BBC真实连接状态，避免后续 load_config 抢跑。
                mfaalog.info("[BbcConnectionManager] 等待BBC自动连接...")
                while time.monotonic() < connect_deadline:
                    status_result = self.send_command('get_connection', {}, timeout=5)
                    if isinstance(status_result, dict):
                        device_available = status_result.get('available', False)
                        device_connected = status_result.get('connected', False)
                        if device_available or device_connected:
                            mfaalog.info(
                                f"[BbcConnectionManager] BBC自动连接成功 "
                                f"(available={device_available}, connected={device_connected})"
                            )
                            return True
                    time.sleep(1)

                mfaalog.warning("[BbcConnectionManager] BBC自动连接超时")
                return False
            
            # 先等待 BBC UI 完全就绪
            mfaalog.info("[BbcConnectionManager] 等待 BBC UI 完全就绪...")
            time.sleep(5)
            
            # 发送连接命令
            mfaalog.info(f"[BbcConnectionManager] 执行连接命令: {connect_cmd}, 参数: {connect_args}")
            result = self.send_command(connect_cmd, connect_args, timeout=timeout)
            
            if not result.get('success'):
                error_msg = result.get('error', '未知错误')
                mfaalog.error(f"[BbcConnectionManager] 连接失败: {error_msg}")
                return False
            
            mfaalog.info("[BbcConnectionManager] 连接命令执行成功")
            if connect_cmd == 'connect_mumu' and result.get('capture_verified'):
                mfaalog.info(
                    f"[BbcConnectionManager] MuMu高速截图校验通过: "
                    f"连接处理={result.get('connection_action')}，displayid={result.get('display_id')}，"
                    f"分辨率={result.get('resolution')}"
                )
            time.sleep(5)
            
            # 验证连接状态
            status_result = self.send_command('get_connection', {}, timeout=5)
            device_available = status_result.get('available', False)
            device_connected = status_result.get('connected', False)
            
            if device_available or device_connected:
                actual = (status_result.get("device_info") or {}).get("emulator_params")
                if not actual or not self.check_emulator_params_match(connect_cmd, connect_args, actual):
                    mfaalog.error("[BbcConnectionManager] 无法确认目标模拟器，停止连接")
                    return False
                mfaalog.info(f"[BbcConnectionManager] 模拟器连接成功 (available={device_available}, connected={device_connected})")
                return True
            else:
                mfaalog.warning(f"[BbcConnectionManager] 模拟器未连接 (available={device_available}, connected={device_connected})")
                return False
        except Exception as e:
            mfaalog.error(f"[BbcConnectionManager] 连接异常: {e}")
            return False
    
    # ==================== 完整重启流程 ====================
    
    def restart_bbc_and_connect(self, connect_cmd: str, connect_args: dict, max_retries: int = 5, stop_check: Optional[callable] = None) -> bool:
        """同一实例只允许一次启动，停止时先取消启动再释放回调端口。"""
        if not self._lifecycle_lock.acquire(blocking=False):
            return False
        try:
            cancelled = lambda: self._closing.is_set() or bool(stop_check and stop_check())
            success = self._restart(connect_cmd, connect_args, max_retries, cancelled)
            if cancelled():
                self._kill_bbc_process()
                return False
            return success
        finally:
            self._lifecycle_lock.release()

    def _restart(self, connect_cmd, connect_args, max_retries, stop_check):
        mfaalog.info(f"[BbcConnectionManager] ========== 开始重启 BBC ==========")
        
        for attempt in range(1, max_retries + 1):
            # 停止检查：MXU post_stop 后立即中止，不再拉起 BBC
            if stop_check():
                mfaalog.info("[BbcConnectionManager] 检测到停止信号，中止 BBC 重启流程")
                return False

            mfaalog.info(f"[BbcConnectionManager] 第{attempt}次启动尝试")
            
            # 清空本次尝试的消息队列和就绪事件
            mfaalog.info(f"[BbcConnectionManager] 清空消息队列和就绪事件 (尝试 {attempt})")
            self.clear_message_queue()

            # 1. 终止本实例之前的进程
            mfaalog.info(f"[BbcConnectionManager] 终止旧BBC进程 (尝试 {attempt})")
            if not self._kill_bbc_process():
                return False
            time.sleep(5)
            if stop_check() or not self._state['callback_listening']:
                return False
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
                    self._bind_local(probe, BBC_TCP_PORT)
            except OSError as exc:
                mfaalog.error(f"BBC 命令端口 {BBC_TCP_PORT} 不可用，请检查其他实例: {exc}")
                return False
            
            # 清除旧进程退出期间收到的就绪通知。连接后仍须核对实际 TCP 对端。
            if stop_check():
                return False
            self._bbc_ready_event.clear()
            self._bbc_ui_ready_event.clear()
            bbc_proc = self._launch_bbc()
            if not bbc_proc:
                mfaalog.error(f"[BbcConnectionManager] BBC进程启动失败 (尝试 {attempt})")
                if attempt < max_retries:
                    time.sleep(5)
                    continue
                else:
                    return False
            
            # 3. 等待 BBC 就绪
            mfaalog.info("[BbcConnectionManager] 等待BBC就绪...")
            ready = self._wait_for_bbc_ready(timeout=30)
            if stop_check():
                return False
            if not ready:
                mfaalog.warning(f"[BbcConnectionManager] BBC就绪超时 (尝试 {attempt})")
                self._kill_bbc_process(bbc_proc)
                if attempt < max_retries:
                    time.sleep(5)
                    continue
                else:
                    return False
            
            # 4. 建立 TCP 连接
            mfaalog.info("[BbcConnectionManager] BBC已就绪，建立TCP连接...")
            connected = self.connect_tcp(timeout=10)
            if stop_check():
                return False
            if not connected:
                mfaalog.warning(f"[BbcConnectionManager] TCP连接失败 (尝试 {attempt})")
                self._kill_bbc_process(bbc_proc)
                if attempt < max_retries:
                    time.sleep(5)
                    continue
                else:
                    return False
            
            # 5. 连接模拟器
            mfaalog.info("[BbcConnectionManager] 连接模拟器...")
            matched = self.connect_emulator(connect_cmd, connect_args, timeout=30)
            if stop_check():
                return False
            if matched:
                mfaalog.info("[BbcConnectionManager] BBC重启并连接成功")
                return True
            else:
                mfaalog.warning(f"[BbcConnectionManager] 模拟器连接失败 (尝试 {attempt})")
                self._kill_bbc_process(bbc_proc)
                if attempt < max_retries:
                    time.sleep(5)
                    continue
                else:
                    return False
        
        return False
    
    def get_state(self) -> dict:
        """获取连接状态"""
        with self._state_lock:
            return self._state.copy()
    
    def get_last_popup(self) -> Optional[dict]:
        """获取最近的弹窗信息"""
        with self._state_lock:
            return self._state.get('last_popup')
    
    def check_emulator_params_match(self, connect_cmd: str, expected_args: dict, actual_params: dict) -> bool:
        """检查模拟器参数是否匹配"""
        try:
            required = {
                "connect_mumu": {"mumu_path", "emulator_index", "app_index", "pkg"},
                "connect_ld": {"ld_path", "emulator_index"},
                "connect_adb": {"ip"},
            }
            if connect_cmd in required and not required[connect_cmd].issubset(actual_params):
                return False
            if connect_cmd == 'connect_mumu':
                # MuMu: 检查 path, index, pkg, app_index
                path_match = bool(expected_args.get('path')) and expected_args['path'] == actual_params.get('mumu_path', '')
                index_match = expected_args.get('index', 0) == actual_params.get('emulator_index', 0)
                pkg_match = expected_args.get('pkg', '') == actual_params.get('pkg', '')
                app_index_match = expected_args.get('app_index', 0) == actual_params.get('app_index', 0)
                return path_match and index_match and pkg_match and app_index_match
            
            elif connect_cmd == 'connect_ld':
                # LD: 检查 path, index
                path_match = bool(expected_args.get('path')) and expected_args['path'] == actual_params.get('ld_path', '')
                index_match = expected_args.get('index', 0) == actual_params.get('emulator_index', 0)
                return path_match and index_match
            
            elif connect_cmd == 'connect_adb':
                # ADB: 检查 IP
                expected_ip = expected_args.get('ip', '')
                actual_ip = actual_params.get('ip', '')
                return bool(expected_ip) and expected_ip == actual_ip
            
            elif connect_cmd == 'auto':
                # auto 模式，只要有参数就算匹配
                return bool(actual_params)
            
            return False
        except Exception as e:
            mfaalog.warning(f"[BbcConnectionManager] 参数匹配检查失败: {e}")
            return False
    
    def cleanup(self):
        """清理所有资源（不关闭永久监听）"""
        self.disconnect_tcp()
        mfaalog.info("[BbcConnectionManager] TCP连接已清理")


# 进程级单例（每个 agent 进程一个实例）
_manager_instance = None
_manager_lock = threading.Lock()

def get_manager() -> BbcConnectionManager:
    """获取或创建 BBC 连接管理器实例（进程级单例）"""
    global _manager_instance
    if _manager_instance is None:
        with _manager_lock:
            # Double-checked locking
            if _manager_instance is None:
                _manager_instance = BbcConnectionManager()
    return _manager_instance


def stop_owned_bbc() -> bool:
    """停止时不创建管理器，也不扫描、终止其他实例的进程。"""
    global _manager_instance
    with _manager_lock:
        if _manager_instance is not None:
            if not _manager_instance.shutdown():
                return False
            _manager_instance = None
        return True
