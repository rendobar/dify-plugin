from dify_plugin import DifyPluginEnv, Plugin

# Tools wait up to 280 s for a job and then fetch the result file: the 300 s default is the ceiling.
plugin = Plugin(DifyPluginEnv(MAX_REQUEST_TIMEOUT=300))

if __name__ == "__main__":
    plugin.run()
