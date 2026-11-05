import asyncio
from pathlib import Path
import ssl
from urllib.parse import urlsplit
import httpx


class HTTPSExecutor:
    def __init__(self, config):
        url = urlsplit(config.url)
        if (url.scheme != "https" or not url.hostname or url.path != "/v1/execute" or url.username
            or url.password or url.query or url.fragment or not Path(config.cert_dir).is_absolute()
            or "\\" in config.url or any(c.isspace() for c in config.url)):
            raise ValueError("Fixed executor HTTPS URL and absolute certificate directory required")
        self.config = config

    async def execute(self, execution_id, token):
        await self.deliver(execution_id,token,"/v1/execute")

    async def verify(self, execution_id, token):
        await self.deliver(execution_id,token,"/v1/verify")

    async def deliver(self, execution_id, token, path):
        directory = Path(self.config.cert_dir)
        context = ssl.create_default_context(cafile=str(directory / "ca.crt"))
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(str(directory / "client.crt"), str(directory / "client.key"))
        async with asyncio.timeout(60):
            async with httpx.AsyncClient(verify=context, trust_env=False, follow_redirects=False, timeout=55) as client:
                async with client.stream("POST", self.config.url.removesuffix("/v1/execute")+path,
                    json={"execution_id":str(execution_id),"lease_token":str(token)}) as response:
                    # Response delivery is only a wakeup acknowledgement. DB ledger is authoritative.
                    if response.status_code != 200:
                        raise ValueError("executor_unavailable")
