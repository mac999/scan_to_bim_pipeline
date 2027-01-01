# title: pipeline for scan to BIM
# author: taewook kang
# version: 1.0.0
# email: laputa99999@gmail.com
# date:  
#   2022.6, taewook kang, init
#   2023.1.2, taewook kang, major update about new stage class dynamically. 
#   2023.1.30, taewook kang, update 
#   2024.2, update

import os, sys, re, json, subprocess, shutil, time
import config

conf = config.config()

class pipeline_stage:
    name = None
    pipe = None
    stage_config = None
    active_run = True
    return_code = 0

    def __init__(self, pipe_obj, name):
        self.name = name
        self.pipe = pipe_obj
        
    def update_docker_io_path(self, path):
        remote_io_root = self.stage_config.get('remote_io_root')
        if remote_io_root == None:
            return path
        remote_io_root = remote_io_root.replace('$bin_path', conf.bin_path)

        # split token list using ':' from remote_io_root. ex) "remote_io_root": "$bin_path:/pcd_pl"
        split = remote_io_root.split(':')
        if len(split) < 2:
            return path
        
        map1 = split[0]
        map2 = split[1]

        # the container has another working directory, so relative paths are made absolute first
        trailing = '/' if path.endswith('/') else ''
        path = os.path.abspath(path) + trailing
        mapped_path = path.replace(map1, map2)
        return mapped_path

    def get_stage_config_params(self):
        input = output = ""

        if self.stage_config == None:
            return None

        input = self.stage_config.get('input')
        output = self.stage_config.get('output')
        filter_type = self.stage_config.get('type')
        if input == None or output == None or filter_type == None:
            return None

        input = self.update_docker_io_path(input)
        output = self.update_docker_io_path(output)

        cmds = []
        cmd = self.stage_config.get('cmd')
        if cmd == None:            
            program_path = conf.bin_path + self.name + "/" + self.name
            if os.path.isfile(program_path + ".py"):
                cmds.append(sys.executable or 'python')     # same interpreter as the app, so a conda env is kept
                program_path = program_path + ".py"
            else: 
                program_path = conf.bin_path + "bin/" + self.name
                if os.path.isfile(program_path + ".exe"):
                    program_path += ".exe"
                if os.path.isfile(program_path) == False:
                    print(f'{self.name}: program not found')
                    self.return_code = 1
                    return None
            
            cmds.append(program_path)
        else:
            cmd = cmd.replace('$bin_path/', conf.bin_path)
            cmds = cmd.split()

        output_fname_tag = output + self.name

        return cmds, input, output, output_fname_tag

    def init(self, input_path = None):
        print('\n*', self.name)

        self.stage_config = self.pipe.get_stage_config(self.name)
        if self.stage_config != None:
            self.stage_config['input'] = conf.get_input_path()
            output_path = conf.get_output_path()
            output_path = output_path + self.name + "/"

            if 'active' in self.stage_config:
                self.active_run = self.stage_config['active']
            print(f'active={self.active_run}')
            if self.active_run == True:
                try:
                    shutil.rmtree(output_path)
                except Exception as e:
                    pass
            if not os.path.exists(output_path):
                os.makedirs(output_path)

            self.stage_config['output'] = output_path

        if self.stage_config != None:
            self.stage_config['input'] = input_path
        
    def set_input_path(self, path):
        self.stage_config['input'] = path

    def set_output_path(self, path):
        self.stage_config['output'] = path

    def run(self):
        output_fname_tag = ""
        try:
            params = self.get_stage_config_params()
            if params == None:
                return ""
            cmds, input, output, output_fname_tag = params
            if self.active_run == False:
                return output_fname_tag

            app_conf = self.pipe.get_app_config()
            root_path = app_conf.root_path
            
            exec_cmd = cmds
            exec_cmd.append("--input")
            exec_cmd.append(input)
            exec_cmd.append("--output")
            exec_cmd.append(output_fname_tag)

            for param in self.stage_config:
                if param == "type" or param == 'cmd' or param == "input" or param == "output" or param == 'note' or param == 'active':
                    continue
                value = str(self.stage_config[param])
                if param == "pdal_pipeline":
                    value = root_path + value
                # lets a stage read what an earlier stage or pipeline wrote for the same input
                value = value.replace('$output_path/', conf.get_output_path())
                exec_cmd.append("--" + param)
                exec_cmd.append(value)

            self.return_code = subprocess.call(exec_cmd)

        except Exception as e:
            print(e)
            self.return_code = 1

        return output_fname_tag         

# pipeline
class pipeline:
    app_config = None
    pipeline_config = None
    pipes = None
    input_folder = ""
    output_folder = ""
    active_run = True

    def __init__(self, name, app_conf):
        self.name = name
        self.app_config = app_conf
        self.stage_results = []
        self.failed = False

    def create_dynamic_pipeline_stage(self, class_name, type_name):
        try:
            def run(self):
                return pipeline_stage.run(self)

            dynamic_stage_class_dict = {
                "run": run
            }

            stage_class = type(class_name, (pipeline_stage, ), dynamic_stage_class_dict)
            obj = stage_class(self, type_name)
            return obj
        except Exception as e:
            print(e)
            pass
        return None

    def create_stage(self, type_name):   # factory design pattern. create instance of class, dynamically
        stage_name = type_name + '_stage'
        try:
            import pipeline_default_stage

            cls = getattr(pipeline_default_stage, stage_name)   # globals()[stage_name]
            obj = cls(self, type_name)
        except Exception as e:
            print('create default ' + stage_name)
            obj = self.create_dynamic_pipeline_stage(stage_name, type_name)
        return obj

    def load(self, fname):        
        print('load pipeline')
        with open(fname, 'r') as f:
            self.pipeline_config = json.load(f)
            # print(self.pipeline_config)

        for p in self.pipeline_config:
            find = re.search(p, self.name) 
            if find == None:
                continue

            self.pipes = list()
            for step in self.pipeline_config[p]:
                name = step['type']
                stage = self.create_stage(name)
                if stage == None:
                    continue

                self.pipes.append(stage)

        return self.pipeline_config

    def get_app_config(self):
        return self.app_config

    def get_stage_config(self, stage_name):
        pipe_stages = self.pipeline_config[self.name]
        if pipe_stages == None:
            return None

        for stage in pipe_stages:
            filter_type = stage['type']
            if filter_type == None:
                break
            if stage_name in filter_type:
                return stage

        return None

    def run(self):
        print('\n* run pipeline')
        print('root path: ', conf.root_path)
        print('bin path: ', conf.bin_path)
        print('data path: ', conf.data_path)
        print('output path: ', conf.get_output_path())

        if self.pipes == None or len(self.pipes) == 0:
            return

        if self.active_run == False:
            return

        input = conf.get_input_path()
        for idx, p in enumerate(self.pipes):
            t0 = time.time()
            p.init(input) 
            input = p.run()
            self.stage_results.append({'stage': p.name, 'active': p.active_run, 'return_code': p.return_code,
                                       'seconds': round(time.time() - t0, 2)})
            if p.return_code != 0:
                print(f'{p.name} failed with exit code {p.return_code}. stop {self.name}')
                self.failed = True
                break