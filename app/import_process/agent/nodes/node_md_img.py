import os
import re
import sys
import base64
from pathlib import Path
from typing import Dict, List, Tuple
from collections import deque

# MinIO相关依赖
from minio import Minio
from minio.deleteobjects import DeleteObject

# 【核心改造1：移除原生OpenAI，导入LangChain工具类和多模态消息模块】
from app.clients.minio_utils import get_minio_client
from app.import_process.agent.state import ImportGraphState
from app.utils.task_utils import add_running_task
# LLM客户端工具类（核心复用，替换原生OpenAI调用）
from app.lm.lm_utils import get_llm_client
# LangChain多模态依赖（消息构造+异常捕获）
from langchain.messages import HumanMessage
from langchain_core.exceptions import LangChainException
# 项目配置
from app.conf.minio_config import minio_config
from app.conf.lm_config import lm_config
# 项目日志工具（统一使用）
from app.core.logger import logger
# api访问限速工具
from app.utils.rate_limit_utils import apply_api_rate_limit
# 提示词加载工具
from app.core.load_prompt import load_prompt

# MinIO支持的图片格式集合（小写后缀，统一匹配标准）
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp"}

def is_supported_image(file_name: str) -> bool:
    """
    判断文件名是否为Minio支持的图片格式
    :param file_name: 文件名（含后缀）
    :return: 是否支持的图片格式
    """
    return os.path.splitext(file_name)[1].lower() in IMAGE_EXTENSIONS

"""
    主要目标：将md中的图片进行单独处理，方便后续模型识别图片的含义！
    主要动作：图片->文件服务器->图片网络地址  （上文截取100个）图片（下文截取100个）-> 视觉模型 -> 图片总结  
            ----> [图片的总结](网络图片地址) 转为 state -> md_content改成新的内容（图片处理后的）|| md_path改为处理后的markdown的地址
    总结技术：
        minio
        视觉模型：提示词 + 访问
    总结步骤：
        1. 校验并获取本次操作的数据
            参数：state -> md_path md_content
            响应：1. 校验后的md_content 2. md文件路径对象 3. md图片文件夹路径对象
        2. 识别md中使用过的图片，才去做下一步（进行图片总结）
            参数：1. md_content 2. images图片的文件夹地址
            响应：[(图片名, 图片地址, (上文, 下文))]
        3. 进行图片的总结和处理（视觉模型）
            参数：第二次响应的[(图片名, 图片地址, (上文, 下文))] || md文件的名称（提示词中 md文件的名称就是存储图片images的文件名）
            响应：{图片名, 总结, ....}
        4. 上传图片minio以及更新md内容
            参数：minio_client || {图片名, 总结, ....} || [(图片名, 图片地址, (上文, 下文))]（minio） || md_content 旧 || md文件的名称
            响应：new_md_content
            
            state[md_content] = new_md_content
        5. 进行数据的最终处理和备份
            参数：new_md_content，原md地址 -> xx.md -> xx_new.md
            响应：新的md地址 new_md_path
            
            state[md_path] = new_md_path
    return state
"""


def step_1_get_content(state: ImportGraphState) -> Tuple[str, Path,  Path]:
    """
    1. 校验md文件是否存在 2. 提取md文件内容  3. 创建images文件夹路径对象
    :param state: 状态
    :return: md内容, md文件路径对象, md图片文件夹路径对象
    """
    function_name = sys._getframe().f_code.co_name
    # 1. 校验并获取本次操作的数据
    md_file_path = state['md_path']
    if not md_file_path:
        logger.error(f"[{function_name}]检查发现没有传入md文件，请传入md文件！")
        raise ValueError(f"[{function_name}]检查发现没有传入md文件，请传入md文件！")
    md_path_obj = Path(md_file_path)
    if not md_path_obj.exists():
        logger.error(f"[{function_name}]检查发现传入的md文件不存在，请传入正确的md文件！")
        raise FileNotFoundError(f"[{function_name}]检查发现传入的md文件不存在，请传入正确的md文件！")
    md_content = state['md_content']
    # 判断一下有没有md_content，如果有就是pdf转过来的，如果没有就是md_to_pdf直接传进来的
    if not md_content:
        # 如果没有再读取
        with open(md_path_obj, 'r', encoding='utf-8') as f:

            md_content = f.read()
        state['md_content'] = md_content
    # 图片文件夹
    # 注意：如果自己传入的md，图片必须叫images
    images_dir_obj = md_path_obj.parent / 'images'
    return md_content, md_path_obj, images_dir_obj


def find_image_in_md_content(md_content, image_file, context_length=100):
    """
    从md_content识别图片的上下文
    约定上下文长度为100
    :param md_content:
    :param image_file:
    :param context_length:
    :return:
    """
    function_name = sys._getframe().f_code.co_name
    results = [] # 存储图片信息
    # 1. 定义正则表达式，通过正则匹配图片
    pattern = re.compile(r"!\[.*?\]\(.*?"+image_file+".*?\)")
    # 2. 查询符合位置
    for item in re.finditer(pattern, md_content):
        start, end = item.span()    # span获取匹配对象起始和结束的位置
        # 截取上下文
        pre_text = md_content[max(0, start-context_length):start]
        post_text = md_content[end:min(end+context_length, len(md_content))]
        results.append((pre_text, post_text))

    # 3. 截取位置前后的内容
    if results:     # 如果有上文和下文，返回图片的第一个上下文位置
        logger.info(f"[{function_name}]图片：{image_file},在上下文{md_content[:100]}中使用了，{len(results)}次，截取第一个上下文：{results[0]}")
        return results[0]
    return None




def step_2_scan_images(md_content: str, images_dir_obj: Path) -> List[Tuple[str, str, Tuple[str, str]]]:
    """
    进行md中图片识别，并且截取图片对应的上下文环境
    :param md_content: md内容
    :param images_dir_obj: 图片文件夹对象
    :return: [(图片名, 图片地址, (上文, 下文))]
    """
    function_name = sys._getframe().f_code.co_name
    targets = []
    # 1. 循环读取images中所有图片，校验在md中是否使用，使用了就截取上下文环境
    for image_file in os.listdir(images_dir_obj):
        # 判断图片格式
        if not is_supported_image(image_file):
            logger.warning(f"{function_name}发现当前文件：{image_file}不是图片格式，无需处理")
            continue
        # 如果是图片，就在md中查询是否存在，如果存在，读取对应的上下文即可（截取第一次使用时，位置的上下文）
        # （上文，下文)
        content_data = find_image_in_md_content(md_content, image_file)
        if not content_data:
            logger.warning(f"{function_name}发现当前图片：{image_file}在md中没有使用，无需处理")
            continue
        targets.append((image_file, str(images_dir_obj / image_file), content_data))
    return  targets
def step_3_get_summary(images_info, name) ->  dict:
    function_name = sys._getframe().f_code.co_name


def step_4_upload_minio(images_summary, images_info, md_content, md_path_obj) -> str:
    function_name = sys._getframe().f_code.co_name


def node_md_img(state: ImportGraphState) -> ImportGraphState:
    """
    节点: 图片处理 (node_md_img)
    为什么叫这个名字: 处理 Markdown 中的图片资源 (Image)。
    未来要实现:
    1. 扫描 Markdown 中的图片链接。
    2. 将图片上传到 MinIO 对象存储。
    3. (可选) 调用多模态模型生成图片描述。
    4. 替换 Markdown 中的图片链接为 MinIO URL。
    """
    function_name = sys._getframe().f_code.co_name
    logger.info(f">>> [{function_name}]开始执行了！现在的状态为:{state} ")
    add_running_task(state['task_id'], function_name)

    # 1. 校验并获取本次操作的数据
    #             参数：state -> md_path md_content
    #             响应：1. 校验后的md_content 2. md路径对象 3. 获取图片的文件夹
    md_content, md_path_obj, images_dir_obj = step_1_get_content(state)
    if not images_dir_obj.exists():
        return state
    # 2. 识别md中使用过的图片，才去做下一步（进行图片总结）
    #             参数：1. md_content 2. images图片的文件夹地址
    #             响应：[(图片名, 图片地址, (上文, 下文))]
    targets = step_2_scan_images(md_content, images_dir_obj)
    #         3. 进行图片的总结和处理（视觉模型）
    #             参数：第二次响应的[(图片名, 图片地址, (上文, 下文))] || md文件的名称（提示词中 md文件的名称就是存储图片images的文件名）
    #             响应：{图片名, 总结, ....}
    images_summary = step_3_get_summary(images_info, md_path_obj.name)
    #         4. 上传图片minio以及更新md内容
    #             参数：minio_client || {图片名, 总结, ....} || [(图片名, 图片地址, (上文, 下文))]（minio） || md_content 旧 || md文件的名称
    #             响应：new_md_content
    #
    #             state[md_content] = new_md_content
    new_md_content = step_4_upload_minio(images_summary, images_info, md_content, md_path_obj)
    #         5. 进行数据的最终处理和备份
    #             参数：new_md_content，原md地址 -> xx.md -> xx_new.md
    #             响应：新的md地址 new_md_path
    #
    #             state[md_path] = new_md_path


    return state