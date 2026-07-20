import requests

from app.conf.mineru_config import mineru_config

from app.core.logger import logger

token = mineru_config.api_key
url = f"{mineru_config.base_url}/file-urls/batch"
header = {
    "Content-Type" : "application/json",
    "Authorization" : f"Bearer {token}"
}
data = {
    "files": ["fdsf"],
    "model_version": "vlm"
}
response = requests.post(url, json=data, headers=header)
# 校验，处理结果
if response.status_code != 200 or response.json()['code'] != 0:
    logger.error(f"[ttt]请求minerU解析接口失败，请检查输入文件路径是否正确！")
    raise RuntimeError(f"[ttt]请求minerU解析接口失败，请检查输入文件路径是否正确！")
