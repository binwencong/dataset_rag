import os
import sys
import time
import shutil
import uuid
import zipfile
from pathlib import Path

import requests
from jinja2.nodes import Tuple

from app.core.logger import logger
from app.import_process.agent.state import ImportGraphState, get_default_state, create_default_state
from app.utils.task_utils import add_running_task, add_done_task
from app.conf.mineru_config import mineru_config


# from app.import_process.agent.state import ImportGraphState


def step_1_validate_paths(state: ImportGraphState) -> Tuple[Path, Path]:
    """
    进行路径校验！ pdf_path 直接异常处理
                local_dir 没有，给予默认值
    :param state: 状态
    :return: pdf文件路径对象, 文件夹路径对象
    """
    function_name = sys._getframe().f_code.co_name
    logger.debug(f">>> [{function_name}] 在md转pdf下开始进行文件校验！！")
    # 1. 常规的非空校验（站在字符串的角度）
    pdf_path = state['pdf_path']
    local_dir = state['local_dir']
    if not pdf_path:
        logger.error(f"[{function_name}]检查发现没有传入文件，无法继续解析！")
        raise Exception(f"[{function_name}]没有传入文件，无法继续解析！")
    if not local_dir:
        local_dir = state['local_dir'] + str(PROJECT_ROOT / 'output')
        logger.info(f"[{function_name}]没有传入local_dir，已自动生成默认值: {local_dir}")

    # 2. 进行文件存在校验
    pdf_path_obj = Path(pdf_path)
    local_dir_obj = Path(local_dir)
    if not pdf_path_obj.exists():
        logger.error(f"[{function_name}]检查发现pdf_path: {pdf_path} 不存在，无法继续解析！")
        raise Exception(f"[{function_name}]pdf_path: {pdf_path} 不存在，无法继续解析！")
    if not local_dir_obj.exists():
        logger.info(f"[{function_name}]检查发现{local_dir}不存在，主动创建{local_dir}")
        local_dir_obj.mkdir(parents=True, exist_ok=True)

    # 3. 返回路径对象
    return pdf_path_obj, local_dir_obj

def step_2_upload_and_poll(pdf_path_obj: Path) -> str:
    function_name = sys._getframe().f_code.co_name
    """
    将pdf文件使用minerU解析，并且获取md文件对应的下载的url地址！！
    :param pdf_path_obj: 上传解析pdf文件的path对象
    :return: str-> url，minerU解析后md文件zip压缩包的下载地址
    """
    # 1. 申请上传解析的地址
    # 前置准备和参数： url api | token | 准备固定格式的请求头
    token = mineru_config.api_key
    url = f"{mineru_config.base_url}/file-urls/batch"
    header = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {token}"
    }
    data = {
        "files":  [
        {
            "name": pdf_path_obj.name,
            "data_id": str(uuid.uuid4())  # 每个文件需要唯一的data_id
        }
    ],
        "model_version": "vlm"
    }
    response = requests.post(url, json=data, headers=header)

    # 2. 校验，处理结果
    if response.status_code != 200 or response.json()['code'] != 0:
        logger.error(f"[{function_name}]请求minerU解析接口失败，请检查输入文件路径是否正确！，错误信息为：{response.json()}")
        raise RuntimeError(f"[{function_name}]请求minerU解析接口失败，请检查输入文件路径是否正确！")
    print("========================================================================")
    print(response.json())
    upload_url = response.json()['data']['file_urls'][0]    # 这个地址上传文件
    batch_id = response.json()['data']['batch_id']  # 处理id，根据这个id进行轮询结果

    # 3. 将文件上传到对应的解析地址
    # 使用Put请求：将pdf_path_obj文件传递到upload_url地址即可！
    # 注意：不能直接使用put！这块很大概率报错！原因：电脑打开了各种代理，put的请求头，添加一些额外的参数头！put会将文件真的转存第三方文件存储服务器上，
    # 而这些存储服务器检查都比较严格！一般都拒绝存储，导致报错！ get和post都是宽进宽出，而put是严进严出！
    http_session = requests.Session()
    http_session.trust_env = False  # 禁止走代理！！！  2. 复用请求对象
    try:
        with open(pdf_path_obj,'rb') as f:
            file_data = f.read()
        upload_response = http_session.put(upload_url,data = file_data)
        if upload_response.status_code != 200:
            logger.error(f"[{function_name}]上传文件到minerU失败，请检查输入文件路径是否正确！")
            raise RuntimeError(f"[{function_name}]上传文件到minerU失败，请检查输入文件路径是否正确！")
    except Exception as e:
        logger.error(f"[{function_name}]上传文件到minerU失败，请检查输入文件路径是否正确！")
        raise RuntimeError(f"[{function_name}]上传文件到minerU失败，请检查输入文件路径是否正确！")
    finally:
        http_session.close()

    # 4. 轮询获取解析结果
    # 循环获取！要确保获取到结果，再先后执行！！！！ 轮询次数：10
    # 设计一个循环，三秒获取一次，最多等待十分钟
    url = f"{mineru_config.base_url}/extract-results/batch/{batch_id}"
    timeout_seconds = 600  # 1s -> 一页pdf
    poll_interval = 3 # 间隔时间3s
    start_time = time.time()
    while True:
        # 4.1 超时判断
        if time.time() - start_time > timeout_seconds:
            logger.error(f"[{function_name}]解析超时，请检查输入文件路径是否正确！")
            raise RuntimeError(f"[{function_name}]解析超时，请检查输入文件路径是否正确！")
        # 4.2 向指定的url地址获取本次解析结果
        res = requests.get(url,headers=header)
        # 4.3 解析结果判断和获取zip_url
        if res.status_code != 200:
            # http状态码判断 1xx 2xx 3xx 4xx 5xx
            if 500 <= res.status_code < 600:
                # 重试
                time.sleep(poll_interval)
                continue
            raise RuntimeError(f"[{function_name}]请求minerU解析接口失败，返回状态码为{res.status_code}！！！")
        json_data = res.json()
        if json_data['code'] != 0:      # 很大概率是token过期了或者没钱了
            raise RuntimeError(f"[{function_name}]请求minerU解析接口失败，返回错误：{json_data['code']}，信息为：{json_data}！！！")
        # 判断下解析状态
        extract_result = json_data['data']['extract_result'][0]
        print("========================================")
        print(extract_result)

        if extract_result['state'] == 'done':
            # 解析完毕可以获取结果
            full_zip_url = extract_result['full_zip_url']
            logger.info(f"已经完成了pdf的解析，耗时：{time.time() - start_time}s，解析结果：{full_zip_url}")
            return full_zip_url
        else:
            # 还没有解析完，继续轮询
            time.sleep(poll_interval)


def step_3_download_and_extract(zip_url: str, local_dir_obj: Path, file_name: str) -> str:

    """
    根据得到的zip路径下载和解压md文件，返回解压后的md文件地址
    :param zip_url: 要下载的地址
    :param local_dir_obj: 存储的文件夹
    :param file_name: pdf的文件名字
    :return: md文件路径对象
    """
    function_name = sys._getframe().f_code.co_name
    start_time = time.time()
    # 1. 下载zip文件，response响应体
    response = requests.get(zip_url)

    if response.status_code != 200:
        logger.error(f"[{function_name}]下载文件失败，请检查输入文件路径是否正确！")
        raise RuntimeError(f"[{function_name}]下载文件失败，请检查输入文件路径是否正确！")
    # 2. 将响应体的zip文件保存到本地
    # 保存文件 output / {filename}_result.zip
    zip_save_path = local_dir_obj / f"{file_name}_result.zip"
    with open(zip_save_path, 'wb') as f:
        # response.content 响应体中的内容
        f.write(response.content)
    logger.info(f"[{function_name}]下载zip文件成功，耗时：{time.time() - start_time}s，保存路径：{zip_save_path}")
    # 3. 清空下旧目录（将上一次处理的文件目录进行删除）
    extract_target_dir = local_dir_obj / file_name
    # 清空文件内容，因为两次解压的文件数量可能不一样，会保留旧数据
    if extract_target_dir.exists():
        shutil.rmtree(extract_target_dir)
    # 创建一个新目录
    extract_target_dir.mkdir(parents=True, exist_ok=True)
    # 4. 对zip文件进行解压
    # python解压模块 zipfile进行zip压缩和解压
    # zipfile.ZipFile(zip_file_path, 'r') as zip_file_obj：创建一个zip文件对象，只能读取，解压
    with zipfile.ZipFile(zip_save_path, 'r') as zip_file_obj:
        # 调用解压方法进行解压即可，参数：解压的目标文件夹 output / file_name
        zip_file_obj.extractall(extract_target_dir)
    # 5. 返回md文件的路径对象
    # 解压后的文件名可能较 {file_name}.md， 低版本也可能较full.md
    md_file_list = list(extract_target_dir.rglob("*.md"))
    target_md_file = None # 存储最终md文件
    for md_file in md_file_list:
        # 检查有没有原文件名的md文件
        if md_file.name == file_name + ".md":
            target_md_file = md_file
            break
        # 检查有没有full.md文件
        elif md_file.name.lower() == "full.md":
            target_md_file = md_file
            break
    # 实在没有的话就获取第一个
    if not target_md_file:
        target_md_file = md_file_list[0]
        logger.warning(f"[{function_name}]没有找到对应的md文件，使用第一个文件：{target_md_file}")
    # 6. 做一个重命名
    if target_md_file.stem != file_name:
        # with_name(new_name)：替换路径里的完整文件名部分，返回全新 Path 对象，原对象不变
        # /output/test.md -> /output/file_name.md
        target_md_file = target_md_file.rename(target_md_file.with_name(f"{file_name}.md"))
    final_md_str_path = str(target_md_file.resolve())
    logger.info(f"[{function_name}]解压zip文件成功，耗时：{time.time() - start_time}s，保存路径：{final_md_str_path}")
    return final_md_str_path


"""
    PDF转换为MarkDown的任务节点
"""
def node_pdf_to_md(state: ImportGraphState) -> ImportGraphState:
    """
    节点: PDF转Markdown (node_pdf_to_md)
    为什么叫这个名字: 核心任务是将 PDF 非结构化数据转换为 Markdown 结构化数据。
    未来要实现:
    1. 进入的日志和任务状态配置
    2. 进行参数校验(local_dir | local_file_path完成字面意思的校验 -》 深入校验校验的文件是否存存在)
    3. 调用mineru进行pdf的解析（local_file_path）返回一个下载文件的地址
    4. 下载zip包，并且解析和提取（local_dir）
    5. 把md_path地址进行赋值，读取md的文件内容md_content赋值（文本内容）
    6. 结束的日志和任务状态配置
    一定要加异常处理！！！
    """
    # 1. 进入的日志和任务状态配置
    function_name = sys._getframe().f_code.co_name
    logger.info(f">>> [{function_name}] 开始执行了！！现在的状态为: {state}")
    add_running_task(state['task_id'], function_name)
    try:
        # 2. 进行参数校验(local_dir | local_file_path完成字面意思的校验 -> 深入校验文件是否存存在)
        # 返回校验后的文件和文件夹Path对象
        pdf_path_obj, local_dir_obj = step_1_validate_paths(state)

        # 3. 调用mineru进行pdf的解析（local_file_path）返回一个下载文件的地址
        # 参数：要解析的pdf文件路径
        # 返回值：zip_url：要下载的zip文件地址
        zip_url = step_2_upload_and_poll(pdf_path_obj)

        # 4. 下载zip包，并且解析和提取（local_dir）
        # 参数：zip_url：要下载的zip文件地址，local_dir：解压后的保存路径，file_name：要保存的文件名
        #       path = Path("data.tar.gz")
        #       path.stem -> data.tar | path.name -> data.tar.gz | path.suffix -> .gz | path.suffixes -> ['.tar', '.gz'] | path.parent -> /home/user/data
        # 返回值：md_path：解压后md文件的真实路径


        md_path_obj = step_3_download_and_extract(zip_url, local_dir_obj, pdf_path_obj.stem)

        # 5. 把md_path地址进行赋值，读取md的文件内容md_content赋值（文本内容）
        # 更新数据
        state['md_path'] = md_path_obj
        state['local_dir'] = str(local_dir_obj)
        # md内容读取，配置给md_content
        with open(Path(md_path_obj),'r',encoding='utf-8') as f:
            state['md_content'] = f.read()
    except Exception as e:
        # 处理异常
        logger.error(f">>> [{function_name}] 使用minerU解析发生了异常，异常信息为: {e}！！")
        raise # 终止工作流
    finally:
        # 6. 结束的日志和任务状态配置
        logger.info(f">>> [{function_name}] 开始执行了！！现在的状态为: {state}")
        add_done_task(state['task_id'], function_name)


    return state

if __name__ == "__main__":

    # 单元测试：验证PDF转MD全流程
    logger.info("===== 开始node_pdf_to_md节点单元测试 =====")

    from app.utils.path_util import PROJECT_ROOT
    logger.info(f"测试获取根地址：{PROJECT_ROOT}")

    test_pdf_name = os.path.join("doc", "hak180产品安全手册.pdf")
    test_pdf_path = os.path.join(PROJECT_ROOT, test_pdf_name)

    # 构造测试状态
    test_state = create_default_state(
        task_id="test_pdf2md_task_001",
        pdf_path=test_pdf_path,
        local_dir=os.path.join(PROJECT_ROOT, "output")
    )

    node_pdf_to_md(test_state)

    logger.info("===== 结束node_pdf_to_md节点单元测试 =====")
