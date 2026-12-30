"""风暴使者专用入口，沿用标准注册、心跳、租约、执行前后摘要检查及上传。"""
from simc_agent_consumer import ConfigError, SimcAgentConsumer, agent_revision, main
from . import variant


class PinnedAgent(SimcAgentConsumer):
    def _reported_revision(self):
        # 独立检出可能尚未合入主线，注册、心跳和领取统一使用实际检出。
        revision = agent_revision()
        if not revision:
            raise ConfigError('无法核对专用节点代码版本')
        return revision

    def _report(self, status='online'):
        if (self.config.host_identifier != variant.HOST or self.config.auto_update
                or self.config.auto_update_simc):
            raise ConfigError('专用节点必须独立登记并关闭两项自动更新')
        report = super()._report(status)
        caps = report['capabilities']
        scene = caps.get('scene_binary', {})
        if (scene.get('binary_sha256') != variant.BINARY or scene.get('binary_revision') != variant.REV
                or scene.get('ptr_dbc_build') != variant.BUILD or scene.get('binary_identity_status') != 'ok'
                or caps.get('native_patchset_sha256') != variant.PATCH):
            raise ConfigError('专用构建或实测凭据不符，禁止启动和自动换版')
        return report

    def _maintain_simc(self, **kwargs):
        raise ConfigError('专用构建不接受通用维护')

    def _run_scheduled_maintenance_if_due(self):
        pass

    def _self_update(self, *args, **kwargs):
        raise ConfigError('请手动核对专用节点代码版本')


if __name__ == '__main__':
    raise SystemExit(main(PinnedAgent))
