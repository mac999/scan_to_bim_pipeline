#include <iostream>
#include <algorithm>
#include <vector>
#include <pcl/console/parse.h>
#include <pcl/ModelCoefficients.h>
#include <pcl/point_types.h>
#include <pcl/io/pcd_io.h>
#include <pcl/filters/project_inliers.h>
#include <pcl/filters/extract_indices.h>
#include <pcl/filters/voxel_grid.h>
#include <pcl/features/normal_3d.h>
#include <pcl/kdtree/kdtree.h>
#include <pcl/search/kdtree.h>
#include <pcl/common/io.h>
#include <pcl/sample_consensus/method_types.h>
#include <pcl/sample_consensus/model_types.h>
#include <pcl/segmentation/sac_segmentation.h>
#include <pcl/segmentation/extract_clusters.h>
#include <pcl/surface/concave_hull.h>
#include <sys/stat.h>
#include <chrono>
#include <climits>
#include <fstream>
#include <boost/filesystem.hpp>

std::string input_filename_ = "";
std::string output_filename_ = "";
int maximum_iteration(100);
float threshold(0.11);
std::string filetype = "pcd";
float min_points_ratio(0.2);
std::string projection_on_plane = "true";
float cluster_tolerance(0.0);	// > 0 splits each plane into parts further apart than this, e.g. walls on both sides of a door
int cluster_min_points(50);	// parts with fewer points are dropped

void showHelp(char *filename)
{
	std::cout << std::endl;
	std::cout << "************************" << std::endl;
	std::cout << "*                        *" << std::endl;
	std::cout << "* PCD PL - HELP          *" << std::endl;
	std::cout << "*                        *" << std::endl;
	std::cout << "***********************" << std::endl << std::endl;
	std::cout << "Usage: " << filename << " input.pcd outputname [Options]" << std::endl << std::endl;
	std::cout << "[Options] :" << std::endl;
	std::cout << "     --h:  Show this help." << std::endl;
	std::cout << "     --input: Input file" << std::endl;
	std::cout << "     --output: Output file" << std::endl;
	std::cout << "     --iteration : Set the maximum number of iterations before giving up(default 1000)" << std::endl;
	std::cout << "     --threshold : Distance to the model threshold(default 0.11)" << std::endl;
	std::cout << "     --projection :projection on model(true, false / default true)" << std::endl;
	std::cout << "     --output_type : File type(pcd, json / default pcd)" << std::endl;
	std::cout << "     --min_points_ratio :  min points ratio" << std::endl;
	std::cout << "     --cluster_tolerance : split each plane into parts further apart than this(default 0, off)" << std::endl;
	std::cout << "     --cluster_min_points : parts with fewer points are dropped(default 50)" << std::endl;
}

void warnUnknownOptions(int argc, char *argv[], const std::vector<std::string> &known)
{
	// options not read here are silently dropped by pcl::console, so a misspelled SBDL key would go unnoticed
	for (int i = 1; i < argc; i++)
	{
		std::string arg = argv[i];
		if (arg.rfind("--", 0) == 0 && std::find(known.begin(), known.end(), arg) == known.end())
			std::cout << "unknown option ignored: " << arg << std::endl;
	}
}

int parseCommandLine (int argc, char *argv[])
{
	//Show help
	if (pcl::console::find_switch (argc, argv, "-h"))
	{
		showHelp (argv[0]);
		return -1;
	}

	//General parameters
	pcl::console::parse_argument (argc, argv, "--input", input_filename_);
	pcl::console::parse_argument (argc, argv, "--output", output_filename_);
	pcl::console::parse_argument (argc, argv, "--iteration", maximum_iteration);
	pcl::console::parse_argument (argc, argv, "--threshold", threshold);
	pcl::console::parse_argument (argc, argv, "--projection", projection_on_plane);
	pcl::console::parse_argument (argc, argv, "--output_type", filetype);
	pcl::console::parse_argument (argc, argv, "--min_points_ratio", min_points_ratio);
	pcl::console::parse_argument (argc, argv, "--cluster_tolerance", cluster_tolerance);
	pcl::console::parse_argument (argc, argv, "--cluster_min_points", cluster_min_points);
	warnUnknownOptions(argc, argv, {"--input", "--output", "--iteration", "--threshold", "--projection", "--output_type", "--min_points_ratio",
		"--cluster_tolerance", "--cluster_min_points"});

	if(input_filename_.empty() || output_filename_.empty())
	{
		std::cout << "--input and --output are required" << std::endl;
		return -1;
	}

	if(input_filename_.find(".pcd") == std::string::npos)
		input_filename_ = input_filename_ + ".pcd";

	std::cout << "input: " << input_filename_ << std::endl;
	std::cout << "output file tag: " << output_filename_ << std::endl;
	std::cout << "option: " << maximum_iteration << ", " << threshold << ", " << filetype;
	return 0; 
}

void WriteFile(std::string filename, pcl::PointCloud<pcl::PointXYZ> &cloud, std::string fileType, int nTailNum)
{
	pcl::PCDWriter writer;
	std::stringstream ss;

	if(fileType.compare("json") == 0)
	{
		ss << filename << "_@" << nTailNum << ".json";

		std::ofstream out(ss.str());
		out <<	" { \"type\": \"MultiPoint\", \n" ;
		out <<  "\"coordinates\"" << ": [ " ;
		for(int i = 0; i < cloud.size(); ++i)
		{
			if(i != 0)
				out << ", ";
			out << "[" << cloud[i].data[0] << ", " << cloud[i].data[1] << ", " <<cloud[i].data[2] << "] ";
		}
    	out << "]\n}";
		out.close();
	}
	else //not json
	{
		ss << filename << "_@"  << nTailNum << ".pcd";
		writer.write<pcl::PointXYZ> (ss.str (), cloud, false); 
	}
}

bool projectOnPlane(pcl::PointCloud<pcl::PointXYZ>::Ptr& cloud, pcl::ModelCoefficients::Ptr& coefficients, pcl::PointCloud<pcl::PointXYZ>::Ptr& cloud_projected)
{
	if(cloud->size() < 3)
		return false;

	pcl::ProjectInliers<pcl::PointXYZ> proj;
	proj.setModelType (pcl::SACMODEL_PLANE);
	proj.setInputCloud (cloud);
	proj.setModelCoefficients (coefficients);
	proj.filter(*cloud_projected);

	return true;
}

struct SegmentRecord
{
	int index, plane, points;
	float a, b, c, d;
};

std::vector<pcl::PointIndices> splitPlane(pcl::PointCloud<pcl::PointXYZ>::Ptr& plane)
{
	std::vector<pcl::PointIndices> parts;
	if (cluster_tolerance <= 0.0f)
	{
		pcl::PointIndices all;
		for (int i = 0; i < (int)plane->size(); i++)
			all.indices.push_back(i);
		parts.push_back(all);
		return parts;
	}
	pcl::search::KdTree<pcl::PointXYZ>::Ptr tree (new pcl::search::KdTree<pcl::PointXYZ>);
	tree->setInputCloud(plane);
	pcl::EuclideanClusterExtraction<pcl::PointXYZ> ec;
	ec.setClusterTolerance(cluster_tolerance);
	ec.setMinClusterSize(cluster_min_points);
	ec.setMaxClusterSize(INT_MAX);
	ec.setSearchMethod(tree);
	ec.setInputCloud(plane);
	ec.extract(parts);
	return parts;
}

void WriteLog(const std::string &fname, int input_points, int planes, int dropped, double seconds, const std::vector<SegmentRecord> &segments)
{
	std::ofstream out(fname);
	out << "{\n \"stage\": \"pcd_to_seg\",\n \"input\": \"" << input_filename_ << "\",\n";
	out << " \"parameters\": {\"iteration\": " << maximum_iteration << ", \"threshold\": " << threshold
		<< ", \"projection\": \"" << projection_on_plane << "\", \"min_points_ratio\": " << min_points_ratio
		<< ", \"cluster_tolerance\": " << cluster_tolerance << ", \"cluster_min_points\": " << cluster_min_points << "},\n";
	out << " \"points\": " << input_points << ",\n \"planes\": " << planes << ",\n \"segments\": " << segments.size()
		<< ",\n \"dropped_points\": " << dropped << ",\n \"seconds\": " << seconds << ",\n \"segment_list\": [";
	for (size_t i = 0; i < segments.size(); i++)
	{
		const SegmentRecord &r = segments[i];
		out << (i ? ",\n  " : "\n  ") << "{\"index\": " << r.index << ", \"plane\": " << r.plane << ", \"points\": " << r.points
			<< ", \"coefficients\": [" << r.a << ", " << r.b << ", " << r.c << ", " << r.d << "]}";
	}
	out << "\n ]\n}\n";
}

int main(int argc, char** argv)
{
	auto start = std::chrono::steady_clock::now();
	int ret = parseCommandLine (argc, argv);
	if(ret < 0)
		return -1;

	// Read in the cloud data
	pcl::PCDReader reader;
	pcl::PointCloud<pcl::PointXYZ>::Ptr cloud (new pcl::PointCloud<pcl::PointXYZ>), cloud_f (new pcl::PointCloud<pcl::PointXYZ>);
	if (reader.read (input_filename_, *cloud) < 0 || cloud->points.empty ())
	{
		std::cout << "failed to read " << input_filename_ << std::endl;
		return -1;
	}

	// Create the segmentation object for the planar model and set all the parameters
	pcl::SACSegmentation<pcl::PointXYZ> seg;
	pcl::PointIndices::Ptr inliers (new pcl::PointIndices);
	pcl::ModelCoefficients::Ptr coefficients (new pcl::ModelCoefficients);
	pcl::PointCloud<pcl::PointXYZ>::Ptr cloud_plane (new pcl::PointCloud<pcl::PointXYZ> ());
	
	seg.setOptimizeCoefficients (false);
	seg.setModelType (pcl::SACMODEL_PLANE);
	seg.setMethodType (pcl::SAC_RANSAC);
	seg.setMaxIterations (maximum_iteration);
	seg.setDistanceThreshold (threshold);
	
	int i=0, nr_points = (int) cloud->points.size ();
	int j = 0;
	int planes = 0, dropped = 0;
	std::vector<SegmentRecord> segments;
	
	std::string outFileName = output_filename_;
  	// boost::filesystem::create_directories(outFileName); // mkdir

	while (cloud->points.size () > min_points_ratio * nr_points)
	{
		// Segment the largest planar component from the remaining cloud
		seg.setInputCloud (cloud);
		seg.segment (*inliers, *coefficients);
		if (inliers->indices.size () == 0)
		{
			std::cout << "Could not estimate a planar model for the given dataset." << std::endl;
			break;
		}

		// Extract the planar inliers from the input cloud
		pcl::ExtractIndices<pcl::PointXYZ> extract;
		extract.setInputCloud (cloud);
		extract.setIndices (inliers);
		extract.setNegative (false);

		// Get the points associated with the planar surface
		extract.filter (*cloud_plane);
		std::cout << "PointCloud representing the planar component: " << cloud_plane->points.size () << " data points." << std::endl;

		// Remove the planar inliers, extract the rest
		extract.setNegative (true);
		extract.filter (*cloud_f);
		*cloud = *cloud_f;

		int kept = 0;
		for (const pcl::PointIndices &part : splitPlane(cloud_plane))
		{
			pcl::PointCloud<pcl::PointXYZ>::Ptr segment (new pcl::PointCloud<pcl::PointXYZ>);
			pcl::copyPointCloud(*cloud_plane, part.indices, *segment);
			kept += (int)segment->size();
			pcl::PointCloud<pcl::PointXYZ>::Ptr projected_cloud (new pcl::PointCloud<pcl::PointXYZ>);
			if(projection_on_plane == "true")
			{
				if(projectOnPlane(segment, coefficients, projected_cloud) == false)
					continue;
				segment = projected_cloud;
			}
			WriteFile(outFileName, *segment, filetype, j);
			segments.push_back({j, planes, (int)segment->size(), coefficients->values[0], coefficients->values[1],
				coefficients->values[2], coefficients->values[3]});
			j++;
		}
		dropped += (int)cloud_plane->size() - kept;
		planes++;
	}

	double seconds = std::chrono::duration<double>(std::chrono::steady_clock::now() - start).count();
	WriteLog(output_filename_ + "_log.json", nr_points, planes, dropped, seconds, segments);
	std::cout << planes << " planes, " << segments.size() << " segments" << std::endl;
	return (0);
}