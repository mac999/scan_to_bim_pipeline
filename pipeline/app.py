# title: application for scan to BIM
# author: taewook kang
# version: 1.0.0
# email: laputa99999@gmail.com
# date: 
# 2022.6. initial
# 2024.2. update
# 
import os, sys, re, argparse, traceback, json, glob, shutil, time
import pipeline, config

# define app
class application:
    pipes = None

    def __init__(self, name):
        self.name = name
        self.config = config.config()
        self.pipes = list()

    def load(self, args, json_pipeline, pipeline_stage, input_file, output_file):
        if args == None:
            return 

        self.config.load(args.config) # '/home/ktw/Projects/pcd_pl/pipeline/config.json'
        self.config.set_pipeline_fname(json_pipeline) # '/home/ktw/Projects/pcd_pl/pipeline/scan_to_bim_test.json'
        if input_file != None:
            self.config.set_input_path(input_file)
        if output_file != None:
            self.config.set_output_path(output_file)
            fname = os.path.basename(json_pipeline)
            try:
                os.makedirs(output_file)
            except Exception as e:
                pass
            shutil.copyfile(json_pipeline, output_file + fname)

        print('load pipeline')
        with open(json_pipeline, 'r') as f:
            self.pipeline_config = json.load(f)
            # print(self.pipeline_config)
                
            for p in self.pipeline_config:
                # print(p)

                find = re.search(pipeline_stage, p) 
                if find == None:
                    continue

                pipe = pipeline.pipeline(p, self.config)
                pipe.load(json_pipeline)
                self.pipes.append(pipe)

    def run(self):
        for p in self.pipes:
            t0 = time.time()
            p.run()
            p.seconds = round(time.time() - t0, 2)

        print('\n* exit pipeline...')
        return not any(p.failed for p in self.pipes)

    def write_log(self, fname, input_file, json_pipeline, stage):
        # the job server and scripts read this instead of parsing the console output
        log = {'input': input_file, 'sbdl': json_pipeline, 'stage': stage,
               'pipelines': [{'name': p.name, 'failed': p.failed, 'seconds': getattr(p, 'seconds', 0.0),
                              'stages': p.stage_results} for p in self.pipes]}
        with open(fname, 'w') as f:
            json.dump(log, f, indent=1)

def is_data_file(fname, data_ext):
    ext = os.path.splitext(fname)[1]
    ext = ext.lower()
    return ext in data_ext

def process_multiple_pipeline(args):
    print('* Begin processing multiple files...\n')

    conf = config.config()
    conf.load(args.config)
    data_ext = getattr(conf, 'data_ext', ['.las', '.laz', '.pcd', '.geojson'])
    pipeline_tag = args.pipeline_tag if args.pipeline_tag else getattr(conf, 'pipeline_tag', 'scan_to_bim.json')

    files = glob.glob(args.input_path)
    print(files)
    failed = 0

    for file in files:
        if is_data_file(file, data_ext) == False:
            continue
        path = os.path.dirname(file)
        name, ext = os.path.splitext(os.path.basename(file))
        print(f'\n\n* Processing pipline of {name}...')

        if args.pipeline != None and args.pipeline != "":
            json_pipeline = args.pipeline
        else:
            json_pipeline = path + '/' + name + '_' + pipeline_tag
        output = args.output_path + name + '/'

        app = application("pcd_pipeline_app")
        app.load(args, json_pipeline, args.stage, file, output)
        if not app.run():
            failed += 1
        app.write_log(output + 'pipeline_log.json', file, json_pipeline, args.stage)

    print('* End Scan to BIM processing.')
    return failed

def main():
    # load argument 
    try:        
        parser = argparse.ArgumentParser()
        parser.add_argument('--config', type=str, default=config.root_dir + "/pipeline/config.json", required=False)
        parser.add_argument('--pipeline', type=str, default='', required=False)
        parser.add_argument('--pipeline_tag', type=str, default='', required=False)   # default comes from config.json
        parser.add_argument('--stage', type=str, default='.*', required=False)
        parser.add_argument('--input_path', type=str, default=config.root_dir + '/input/*.*', required=False)
        parser.add_argument('--output_path', type=str, default=config.root_dir + '/output/', required=False)
        args = parser.parse_args() # ["--config", "/home/ktw/projects/pcd_pl/pipeline/config.json", "--pipeline", json_pipeline, "--input", file, "--output", output])

        failed = process_multiple_pipeline(args)
    except Exception as e:
        traceback.print_exc()
        failed = 1
    # nonzero when a stage failed, so callers need not parse the output
    sys.exit(1 if failed else 0)

if __name__ == "__main__":
    main()