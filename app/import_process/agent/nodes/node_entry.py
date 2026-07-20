import sys
from app.core.logger import logger
from app.import_process.agent.state import ImportGraphState
from app.utils.task_utils import add_running_task, add_done_task


def node_entry(state: ImportGraphState) -> ImportGraphState:
    """
    节点: 入口节点 (node_entry)
    为什么叫这个名字: 作为图的 Entry Point，负责接收外部输入并决定流程走向。
    未来要实现:
        1. 进入接口的日志输出【节点+核心参数】
            记录任务状态【哪个任务开始了】 -> 给前端推送信息（埋点）

        2. 参数校验（local_file_path -> 没有传入文件 -> end /
                    local_dir -> 没有传入输出的文件夹 -> 创建一个临时）

        3. 解析文件类型，修改state对应的参数 local_file_path -> md | pdf
            -> is_md_read_enabled  || is_pdf_read_enabled  = True
            -> md_path || pdf_path = local_file_path
            -> file_title = 读取文件名

        4. 结束节点的日志输出【节点+核心参数】
            记录任务状态【哪个任务结束了】
    """
    # 1. 进入接口的日志输出【节点+核心参数】
    #             记录任务状态【哪个任务开始了】 -> 给前端推送信息（埋点）
    function_name = sys._getframe().f_code.co_name
    logger.info(f">>> [{function_name}]开始执行了！现在的状态为:{state} ")
    add_running_task(state['task_id'], function_name)

    # 2. 进行必要的空校验判定
    local_file_path = state['local_file_path']
    if not local_file_path:
        logger.error(f"[{function_name}]检查发现没有传入文件，无法继续解析！")
        return state
    # 3. 判定并且完成属性赋值
    if local_file_path.endswith(".md"):
        state['is_md_read_enabled'] = True  # 启用MD文件读取
        state['md_path'] = local_file_path  # MD文件路径
        state['file_title'] = local_file_path.split("/")[-1]  # 截取文件标题
    elif local_file_path.endswith(".pdf"):
        state['is_pdf_read_enabled'] = True
        state['pdf_path'] = local_file_path
        state['file_title'] = local_file_path.split("/")[-1]
    else:
        logger.error(f"[{function_name}]检查发现传入的文件格式有误，请传入md或pdf文件！")



    # 4. 结束节点的日志输出【节点+核心参数】
    #             记录任务状态【哪个任务结束了】 -> 给前端推送信息（埋点）
    function_name = sys._getframe().f_code.co_name
    logger.info(f">>> [{function_name}]开始结束了！现在的状态为:{state} ")
    add_done_task(state['task_id'], function_name)


    return state