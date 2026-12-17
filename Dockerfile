FROM public.ecr.aws/lambda/python:3.12

COPY src/filings_knowledge_graph ${LAMBDA_TASK_ROOT}/filings_knowledge_graph

CMD ["filings_knowledge_graph.lambda_handler.handler"]
